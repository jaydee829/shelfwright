# A Reader's Own Claude Key (stage 5 of the own-key design, GH #192) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or
> superpowers:executing-plans to build this plan slice by slice. Each slice is one PR.

**Goal:** A reader pastes their own Claude API key in Settings. Shelfwright checks it, stores it encrypted with
Cloud KMS, and from the next message runs that reader's chat on Claude, billed to their key, within a daily cap they
choose. A reader without a key gets exactly what they get today.

**Spec:** `docs/superpowers/specs/2026-12-16-own-claude-key-design.md`: the owner's decisions of 16 Dec; approach
sections 4 to 7; "The settings screen"; "Staged delivery", stage 5; "Security and privacy"; "Testing strategy"; "New
dependencies"; appendices C, E, G and J. **Where the spec says "fallback with notice", ADR-148 rules** (PR #460,
branch `feat/190-web-stop-and-ask`): a failure before any tool stops the turn and asks; no other model answers unless
the reader presses "Answer with the standard model".

**Issue:** #192 (and the record on it, issue comment 8236003032). OpenAI is #191 and out of scope.

**Status of this document:** written read-only on 31 Dec 2026. Nothing was run, installed, paid for or touched in
production. Every statement about the code comes from reading it. File and line references are at these heads:

| Ref | Head | What it is |
|---|---|---|
| `#460` | `8dda5edc` | PR #460's branch, the state stage 5 starts from (routing, turn, stream, frontend); merged into main as `b7c93213` on 31 Dec |
| `main` | `f8c6e2a5` | `origin/main` when the plan was first written |
| `byok` | `e67e9c04` | `origin/feat/byok` (PR #157, parked); never merged or rebased |
| `mock` | `d8a12436` | `origin/mock/192-own-key-settings` (PR #275, the approved mock-up) |

Lines without a ref are at `#460`.

## Decided, 31 Dec 2026

The owner answered the five questions of section 9 and approved the rest of the plan ("The rest are approved,
commence building 192 with subagents"). In his sense:

1. **The dependency:** add `google-cloud-kms`. The lock's diff is shown to him with S1.
2. **One rule everywhere: no model other than the reader's answers without the reader's press for that message.** A
   key marked "not working" AND the reader's own daily cap (or Shelfwright's bound of 200) both stop the message and
   ask: "Answer with the standard model" and "Open Settings". A label alone is too subtle a sign that the reader was
   moved. The Settings sentence "After that, Shelfwright's standard model answers until tomorrow" changes to match.
3. **No pilot phase.** `CLAUDE_OWN_KEYS` has two states: unset (off for every account) and on for every account. No
   value limits it to the allow-list. The owner uses his own key in production before readers are told. Stage 4's
   allow-listed route on the app's key stays for his testing; a reader's own key, when switched on, wins.
4. **Presets as the mock-up:** Economy and Balanced offered, Best shown as coming later; default Balanced.
5. **Limits as the design:** own-key turns do not count toward the free daily limit; Shelfwright's own bound is 200
   own-key turns a day; the reader's cap is 1 to 200, default 30.

PR #460 (ADR-148) is merged, so every slice builds on main.

---

## 0. The short answer: how big is this?

The owner's view (31 Dec): *"we have a secure key store and the approved settings screen, so that isn't a huge
lift."* Mostly right, with two corrections:

- **What is lifted is real but small.** The parked store is about 235 lines of code (`core/byok.py` 98,
  `api/credentials.py` 137) and about 630 lines of tests. The mock-up is about 540 lines (component, CSS, test). Of
  these, the race handling on first save, the lazy KMS client and its test seam, the component's layout and states,
  and the test shapes carry over. The crypto needs the binding the design adds, the endpoints need a different check
  call and three more operations, and the component needs to be wired to an API that does not exist yet.
- **The larger half is new, and it is the half that touches the live chat path:** routing a turn to the reader's key,
  decrypting at the start of the turn, the daily cap (which needs a new usage column), the "not working" mark, the
  free limit that must stop counting own-key turns, and the stop-and-ask wording for "your key". Stage 4 already did
  the hard part of Claude in the web chat; stage 5 adds a second key source to it.

Estimate: **six PRs, about 5,000 changed lines in all, roughly 60% of it tests**, of which about 1,000 lines are
lifted. For scale: stage 4 was five PRs and about 6,500 added lines, plus #460's 1,900. Two of the six PRs touch the
key and need an independent security review; one carries a migration; two carry screenshots.

---

## 1. What exists, piece by piece

Size is changed lines in the PR that lands it, tests included. Risk: **C** credential handling, **M** migration,
**L** the live chat path, **V** visual.

| Piece | Where | Used how | Size | Risk |
|---|---|---|---|---|
| `user_credentials` table: `user_id`, `vendor` (primary key together), `encrypted_key`, `kms_key_name`, timestamps | `main`: `db/models.py:529-548`; migration `c804d02d6fbb_multi_user_foundation.py:83-96` | As is, with vendor `anthropic`. **New columns** beside it (section 4.6). Nothing on main writes the table today. | ~40 (model) | M |
| KMS encrypt and decrypt, lazy cached client, `set_kms_client` test seam, typed errors | `byok`: `core/byok.py:37-85` | **Lifted with changes:** bind the ciphertext to reader and vendor (KMS additional authenticated data); decrypt with the row's `kms_key_name` and refuse a row whose key name differs from the configured one (the byok code reads `KMS_KEY_NAME` per call "so an operator can point at a new key without a redeploy", `byok.py:2-4`, which appendix E forbids); return a secret type that prints `***`, not a `str` (`byok.py:76-85`); wrap errors with no chain (`byok.py:84` chains with `from e`); rename to `core/claude_keys.py`. | ~180 | C |
| Endpoints: status, save, remove; first-save race on the primary key (savepoint, re-read, update); 503 when KMS is not configured | `byok`: `api/credentials.py:65-137` | **Lifted with changes:** new path under `/api/me/claude-key` (main namespaces user routes, ADR-063); the check call is Anthropic's, not Gemini's (`credentials.py:36-54`); add settings (switch, preset, cap), "try again", the hint, refusal of Admin keys, a rate limit, a request model that never echoes the key. The tier flip to `byok` is dropped (spec section 6). | ~300 | C |
| Endpoint and crypto tests, including the db_integration round trip | `byok`: `test/unit/test_credentials_api.py`, `test_byok_crypto.py`, `test/integration/test_credentials_db.py` | **Lifted as shapes.** Their fake KMS reverses bytes and ignores any binding (`test_credentials_db.py`, fake at the top), so it would pass with the binding missing. The new fake must refuse a decrypt whose binding differs. | ~600 | C |
| "The leak test for the key field" | `byok`: `frontend/src/views/SettingsView.test.tsx` ("renders the key paste field as a password input with autocomplete off") | **Not a leak test.** It checks the input's type. The real leak tests (canary through every path) are new. | new, ~250 | C |
| KMS infra script | `byok`: `infra/10-kms.sh` | **Lifted** as `infra/14-kms.sh` (10 to 13 are taken on main). Grants `roles/cloudkms.cryptoKeyEncrypterDecrypter` to the API's runtime account. The owner runs it. | ~25 | C |
| `KMS_KEY_NAME` deploy variable | `byok`: `.github/workflows/deploy.yml` (always set) | **Changed:** set only when a repo Variable says so, as stage 4's `CLAUDE_WEB_SECRETS` does (`main`: `deploy.yml:234-263`). Unset, the deploy's flags are today's. | ~15 | L |
| Settings section: switch, paste field, presets with tooltip, daily limit, saved / switched off / not working / refused states | `mock`: `frontend/src/components/ClaudeKeySettings.tsx` (297), `.css` (122), `.test.tsx` (124), QC scenario `frontend/qc-claude-key.tsx` (112) | **Lifted with named changes** (section 2, slice S4). Not wired to anything today. | ~650 | V |
| The line under a reply, including "Claude Sonnet 5.5, your key" | `#460`: `frontend/src/lib/replyModel.ts` (`replyModelText`, the `key_source === 'reader'` branch) | **As is** for own-key replies. No new wording: the cap stops and asks (decision 2), it does not label. | 0 | |
| Stop-and-ask block with two buttons | `#460`: `frontend/src/components/ChatOffer.tsx`, sentences in `frontend/src/api/client.ts:552-590` | **Changed wording** for a reader's own key; "Open Settings" in place of "Try again" for a key that Anthropic refused, a marked key and the daily cap (section 5.6). | ~150 | V |
| Route with `key_source` | `chat/backend.py:61-80` ("A route never carries a key", `:64`) | **As is.** `key_source="reader"` already exists in the type. | 0 | |
| Routing | `chat/routing.py:143-191` (`web_route`), `:194-198` (`chosen_standard`) | **Grows** (section 5). Today it reads only the environment. | ~200 | L |
| The Claude web backend | `agents/claude_chat.py:514-548` (`open`), `:551-575` (`ClaudeWebChatBackend`) | **Changed:** `open` refuses a route whose key source is `reader` today (`:528-531`). It gains a reader branch that decrypts the key off the event loop. | ~120 | C, L |
| The guarded client | `agents/claude_client.py:199-248`; `OPEN_ATTRIBUTES` `:100` | **As is** for turns: the key is already an argument only (ADR-139). The check call needs its own door: `models` is shut on the facade (`:100`). | ~150 (check call) | C |
| Usage rows with `key_source` | `core/usage.py:67-126`; `claude_chat.py:305` (`_meter`) | **As is** for `key_source`. **New:** a `turn_id` column on own-key rows, for the cap (spec appendix J; stage 4 left it to #192, plan `2026-12-31-claude-web-chat.md:105-107`). | ~40 + migration | M |
| Budgets | `core/budgets.py:33-45` (`chat_turns_today`), `:48-59` (grounded counts only `app` rows), `:62-77` (`chat_turn_allowed`) | **Changed:** the free count leaves out own-key turns; a new own-key count; the check runs after routing (it runs before it today, `api/main.py:665-670`). | ~120 | L |
| Tiers | `core/tiers.py:44-63` (`byok` tier from a `gemini` row) | **As is.** A Claude row never sets the `byok` tier (pinned by a test). | ~15 (test) | |
| Who answered, stored on the reply | `db/models.py:422-434` (four nullable columns, ADR-146) | **As is.** Own-key replies store `anthropic`, the Librarian's model, `reader`. | 0 | |
| Eval | `evals/holdout.py:104` ("a secret is never copied"), `evals/tables.py:55` | **As is.** The eval never reads reader keys. | 0 | |

---

## 2. Slices

Every slice is one PR that leaves main working and changes nothing for a reader without a key. Order is the order of
dependency.

PR #460 is merged (main `b7c93213`), so no slice waits for it. S1, S2 and S4 do not touch the chat path and can be
built side by side; S3 needs S1 (and S2's check call for the mark to clear); S5 needs S3; S6 is merged last.

### S1. The key store and its columns (one migration)

- **Ships:** `core/claude_keys.py` (lifted from `byok/core/byok.py` with the changes in section 1), the secret type
  `ReaderKey`, the dependency (section 7; decided 31 Dec), the migration (section 4.6), the model changes,
  `infra/14-kms.sh` (not run), the runbook `docs/runbooks/own-claude-key-migration.md` modelled on
  `messages-answered-by-migration.md`. An ADR.
- **Must not change:** anything a reader sees; any code path that runs today. Nothing calls the module yet.
  `tiers.effective_tier` still counts only `gemini` rows.
- **Tests:**
  - Unit, on a strict fake KMS: round trip; a ciphertext copied to another reader or vendor does not decrypt
    (`test_claude_keys.py::test_a_row_copied_to_another_reader_does_not_decrypt`); a row whose `kms_key_name` is not
    the configured key is refused before any KMS call; `KMS_KEY_NAME` unset raises "not configured"; every KMS error
    leaves as our error with no `__cause__` or `__context__`.
  - Leak, with a canary key: `repr`, `str`, f-string, `json.dumps`, `pickle` and `copy` of `ReaderKey` show no key;
    the canary is in no log record (all loggers at DEBUG), exception text or `repr` on each failing encrypt and
    decrypt.
  - Import guard: a test that walks the package and fails if any module outside `api/claude_key.py` and the Claude
    web backend imports the decrypt function (enrichment, jobs, `mcp/`, `evals/`, `scouts/` never may). IAM cannot
    enforce this (section 6.2), so a test must.
  - db_integration: upgrade adds the columns and downgrade removes them (`test_user_credentials_claude_columns_db.py`,
    the shape of `test_usage_cache_columns_db.py:67`); **the pre-migration-schema test (rule 11):** with the new
    columns dropped (the `pre_migration` fixture those suites use), a Gemini usage row of the new code still writes
    and `tiers.effective_tier` still answers, as `test_usage_cache_columns_db.py:75` does for the cache columns.
- **Review:** independent security review (crypto, binding, error wrapping, the import guard).
- **Migration:** yes. **Screenshots:** no.
- **The owner's:** reading the lock's diff in the PR; the production migration, by the runbook, before
  any image that names the columns deploys (the start-up guard refuses such an image on an older schema).
- **Size:** about 750 lines.

### S2. The endpoints and the check call

- **Ships:** `api/claude_key.py` under `/api/me/claude-key` (section 4.2); `agents/claude_key_check.py`, the one
  free call that checks a key (section 4.3); a per-account rate limit on save and try-again; the feature gate
  (section 6.4: with the gate off every route answers "not available" and nothing reads the table).
- **Must not change:** chat; any other endpoint; `user_credentials` rows for vendor `gemini` (none exist; a test pins
  that a `gemini` row is never read or written here).
- **Tests:**
  - Unit API tests on a fake Anthropic transport and fake KMS: each state of status; save with each refusal (empty,
    too long, not a string, Admin key, each check failure kind); replace overwrites in one statement; the first-save
    race (lifted); remove is idempotent; settings validation (unknown preset, cap out of range, Best while not
    offered); try again clears the mark on success and sets it on failure; the rate limit.
  - **Leak tests** (`test_claude_key_leaks.py`): a canary key through save on every path above, plus a KMS failure, a
    database failure and FastAPI's request-validation error (a body where the key has the wrong type, an extra
    field, a malformed JSON body). Assert the canary is in no response body or header, no log record at DEBUG, no
    stdout or stderr line, no exception text, and no column of the stored row except as ciphertext.
  - db_integration (`test/integration/test_claude_key_db.py`): save, replace, remove, settings and try again on
    Postgres with the strict fake KMS; the timestamps; a `gemini` row untouched.
  - **E2e-shaped, through the API** (TestClient, the real router and auth override): save, read status, switch off,
    switch on, change preset and cap, try again, replace, remove, read status. The order an owner will click.
- **Review:** independent security review.
- **Migration:** no. **Screenshots:** no.
- **The owner's:** nothing to merge it. KMS must exist before it does anything in production (S6).
- **Size:** about 1,100 lines.

### S3. A turn on the reader's key

- **Ships:** `web_route` grows (section 5); the budget check moves after routing; the reader branch of the Claude
  backend's `open` (decrypt in a worker thread; a KMS failure is `unavailable`); `turn_id` on own-key usage rows; the
  own-key count (cap and the bound of 200); the "not working" mark on the four key kinds; the free count leaves out
  own-key turns; the error frame carries `key_source` for a reader's key; the `chat_route` line names
  `why=own_key`; the warm-up also runs when the feature is on. An ADR.
- **Must not change:** any byte of a turn for a reader without a key switched on: frames, stored rows, usage rows,
  logs. Stage 4's allow-listed route for an account without a key switched on. The eval.
- **Tests:**
  - Routing unit table (`test_chat_routing.py`): every row of section 5.2, including faults before and after the row
    is read.
  - **Invariant probe:** with the feature off, a turn makes zero queries to `user_credentials` and zero KMS calls (a
    counting fixture, the house pattern of `test_two_phase_sessions.py`). With it on, a reader without a row makes one
    query and zero KMS calls.
  - **E2e-shaped, through `/api/chat`** with a fake Anthropic transport and fake KMS (extend
    `test_api_chat_claude_fallback.py`): every kind before and after a tool on a reader's route (frames, the offer,
    `key_source` on the frame, what is stored, usage rows with `turn_id`, the mark); a marked key stops at routing; the
    cap reached and the 200 bound stop at routing with the offer (no Anthropic call, nothing stored); "Answer with the standard model" after a reader's stop; a key removed while a turn runs
    (the turn finishes with the key it holds); switch off mid-conversation takes effect on the next message.
  - **Leak test:** the canary key through a successful turn and every failing path above. It is in no log record,
    stdout line, frame, stored message, usage row, span attribute (an in-memory exporter) or exception `repr`. Extends
    the seven-path test ADR-148 added.
  - Conformance item 11 ("a provider failure carries no secret") runs on the reader route.
  - db_integration: the own-key count with `turn_id`; the free count leaves out own-key turns and still counts a
    chosen standard turn; the grounded budget still ignores `reader` rows (`test_budgets_db.py`).
- **Review:** independent security review, then the adversarial pass CLAUDE.md asks for on concurrency and time
  windows: two parallel turns at cap minus one; a switch or Remove during a turn; KMS slow or down; the mark written
  while a second turn reads it.
- **Migration:** no (uses S1's). **Screenshots:** no (backend only; the frames are new fields the client ignores until
  S5).
- **The owner's:** nothing to merge it; it does nothing in production until S6's switch.
- **Size:** about 1,350 lines.

### S4. The Settings section (screenshots)

- **Ships:** `ClaudeKeySettings` lifted from the mock-up, wired to S2's API in `SettingsView`; shown only when status
  says the feature is on (`KMS_KEY_NAME` set). Named changes from the mock-up:
  1. "helpers" becomes "agents" in the tooltip (the record on #192).
  2. Fresh screenshots of the not-working state with the restyled radio buttons (the record on #192).
  3. The daily limit's input allows 1 to 200, not 1 to 500 (`mock`: `ClaudeKeySettings.tsx`, `max={500}`), matching
     Shelfwright's bound (spec section 6).
  4. "Add credit" shows only when the reason is no credit; the mock-up shows it for every broken key.
  5. Decision 2: the not-working line and the daily limit's line no longer promise the standard model. The mock-up's
     "Your chats are answered by Shelfwright's standard model, within the free daily limit" and "After that,
     Shelfwright's standard model answers until tomorrow" become, for example, "Until it works again, each message
     stops and asks whether the standard model should answer" and "After that, each message stops and asks whether
     Shelfwright's standard model should answer, until tomorrow." Final words are the owner's at the screenshots.
  6. One sentence on what goes to Anthropic (spec "Security and privacy"); the mock-up has none.
  7. Decision 4: Economy and Balanced offered, Best shown as coming later (as the mock-up), default Balanced.
     Economy's "cost estimate to come" gets a figure or stays, at the owner's look.
  8. The draft key is cleared from component state on success and on leaving the page, and the client never logs or
     caches the request body.
- **Must not change:** the Libraries section; anything while the feature is off (the section is not rendered; a test
  pins it).
- **Tests:** component tests of every state and transition; the API client's requests and its errors; a test that the
  key never reaches `localStorage`, `sessionStorage` or a URL; the QC scenario updated.
- **Review:** ordinary review. **Migration:** no.
- **Screenshots:** yes, desktop and phone, light and dark, every state. The owner looks before merge.
- **The owner's:** the look.
- **Size:** about 650 lines (about 540 lifted).

### S5. The chat's words for a reader's own key (after S3; screenshots)

- **Ships:** the reader-key sentences (section 5.6); "Open Settings" in place of "Try again" for a key Anthropic
  refused, a marked key and the daily cap; the two stops at routing (marked key, daily cap) with their sentences.
- **Must not change:** every sentence and button for the app's key (stage 4's allow-listed route) and for Gemini
  turns; pinned by the existing `client.test.ts` tables.
- **Tests:** `client.test.ts` tables for both key sources; `ChatView` tests of the block with "Open Settings" for each
  kind that has it, and of the standard-model press after a stop at the cap.
- **Review:** ordinary review. **Migration:** no.
- **Screenshots:** yes, desktop and phone, light and dark.
- **The owner's:** the look.
- **Size:** about 330 lines.

### S6. The switch (deploy and runbook)

- **Ships:** the deploy change (section 6.4: `CLAUDE_OWN_KEYS` unset is off, `enabled` is on for every account);
  `docs/runbooks/own-claude-key-switch-on.md` (KMS, IAM, the Variable, the deploy, the owner's own key first, checks,
  then readers are told, switch off), modelled on `claude-web-chat-switch-on.md`.
- **Must not change:** with the Variable unset, the deploy's flags byte for byte (a test of the workflow text, as
  stage 4's S3 has).
- **Tests:** the workflow test; nothing else runs.
- **Review:** ordinary review.
- **Migration:** no. **Screenshots:** no.
- **The owner's:** everything in section 6.
- **Size:** about 230 lines.

### Summary

| Slice | Size | Migration | Owner steps | Needs first |
|---|---|---|---|---|
| S1 key store | ~750 | yes | see the lock's diff; prod migration | nothing |
| S2 endpoints | ~1,100 | no | none to merge | S1 |
| S3 turn on the reader's key | ~1,350 | no | none to merge | S1 (S2 for the mark to clear) |
| S4 Settings section | ~650 | no | the look (screenshots) | S2 |
| S5 chat words | ~350 | no | the look (screenshots) | S3 |
| S6 the switch | ~230 | no | KMS, IAM, Variable, deploy, his own key first, then tell readers | S1 to S5 (merged last) |

---

## 3. The key's whole life

Every place the plaintext key exists, for how long, and what proves it does not leak. "Canary" means a test key
string searched for everywhere afterwards.

| # | Place | How long | What proves it does not leak |
|---|---|---|---|
| 1 | The browser's paste field and React state (`draft`) | Until saved, cancelled or the page is left | `type="password"`, `autoComplete="off"`, `spellCheck={false}` (`mock`); S4 test: cleared on success and unmount; never in storage or a URL. No error reporter exists in the frontend (checked: none in `frontend/src`). |
| 2 | The HTTPS request body (`PUT /api/me/claude-key`) | One request | Body, never URL or header; Cloud Run logs the path only. The request model holds it as a secret type. S2 leak test: canary in no response, including FastAPI's 422 body, which by default can quote the input (spec appendix G: treated as a leak until a test shows otherwise). |
| 3 | The check call to Anthropic | One call, a few seconds | A client of its own built like the turn's (explicit key, no environment, `trust_env=False`, SDK logging refused, OpenTelemetry off, `claude_client.py:199-248`); errors wrapped with no chain, without the API's message. S2 leak test on each failure kind. |
| 4 | The KMS encrypt request | One call | The plaintext goes to KMS over Google's client; the binding to reader and vendor goes with it. Errors are ours with no chain and no message from KMS. S1 leak test. |
| 5 | The row | Until Remove | Ciphertext only, bound to `(reader, vendor)`; plus the last four characters as a hint (the spec allows this, "Security and privacy"). db_integration test: the canary's bytes appear in no column. Never copied by the eval (`evals/holdout.py:104`). |
| 6 | Decryption for a turn | At the start of the reader's own turn, in `open`, in a worker thread | Only the Claude web backend's reader branch and the Try-again endpoint may call decrypt (S1 import guard). Never in a ContextVar or the environment, so no tool can read it (spec "Security and privacy"). |
| 7 | The turn's conversation object | One turn | Held as `ReaderKey`, which prints `***`; `ClaudeConversation.__repr__` already leaves the key out (`claude_chat.py`, "Holds the key (out of `repr`)"). Today it holds a bare `str` (`:604`); S3 keeps it wrapped until the client is built. |
| 8 | The two clients of the turn | One turn; closed at the end of `asend`, also on error and cancellation (`turn_clients`, `:154`) | ADR-139's residual stands: the key is in the client's fields; never log the client. The facade shuts every attribute but `messages` and `close`. S3 leak test at DEBUG everywhere. |
| 9 | Errors | Any failure | `ClaudeCallError` and `ChatBackendError` carry a kind, never the API's message, raised with no chain (ADR-139). `chat.stream` logs "chat turn failed" with a traceback (`stream.py:101`); no frame locals are rendered (operator rule, ADR-139). S3 leak test on every kind. |
| 10 | Logs | Never | The SDK's content log lines are filtered; `ANTHROPIC_LOG` refuses the client; production does not run at DEBUG. Routing and endpoints log reasons and counts, never the key, hint, reader id or body. Leak tests in S1 to S3 capture every logger at DEBUG and stdout/stderr. |
| 11 | Spans | Never | SDK OpenTelemetry off (`claude_client.py:238`); the key is a header, which no span records. S3 leak test with an in-memory exporter. |
| 12 | Usage rows | Never | Rows hold vendor, model, counts, `key_source="reader"`, `turn_id`. S3 leak test reads every column. |
| 13 | SSE frames and stored messages | Never | Frames carry kind, offer and `key_source`, never a message from Anthropic. S3 leak test reads every frame and stored row. |
| 14 | The eval | Never | The eval reads `CLAUDE_CHAT_API_KEY` from its environment and records a fingerprint (ADR-095); it never reads `user_credentials`. S1's import guard includes `evals/`. |
| 15 | Process memory after the turn | Until garbage collection | Python cannot wipe a `str`. A residual, named in the ADR: only a memory dump of the instance could show it. |

**What the parked code does that the design or ADR-139 would now refuse:**

1. No binding to reader and vendor: a ciphertext copied onto another row decrypts as theirs (`byok.py:68-73`).
2. `KMS_KEY_NAME` is read per call so the service can be pointed at a new key (`byok.py:2-4`); decrypt ignores the
   row's stored `kms_key_name` (`byok.py:80-82`). The spec: never point the service at a different key once rows exist.
3. `decrypt_key` returns a bare `str` (`byok.py:85`); the spec asks for a type that prints `***`.
4. `ByokKeyError(...) from e` chains the KMS error (`byok.py:84`), and the endpoints raise `HTTPException(...) from e`
   (`credentials.py:92`, `:100`). ADR-139 raises outside the handler, linked to nothing.
5. The body model is `api_key: str` (`credentials.py:57-58`), and there is no test of FastAPI's 422 body.
6. No rate limit on save (the spec asks for one so the endpoint cannot test stolen keys in bulk).
7. The tier flips to `byok` when a row exists (`credentials.py:4-6`); the spec drops that for a Claude key.
8. The design's "leak test for the key field" is the frontend's password-type check, not a leak test.

---

## 4. The store and the endpoints

### 4.1 Crypto (`core/claude_keys.py`)

- `encrypt(plaintext, *, user_id, vendor) -> (ciphertext, key_name)` and `decrypt(row) -> ReaderKey`.
- The binding: KMS's additional authenticated data, the bytes of `"shelfwright/user_credentials/{user_id}/{vendor}"`.
  A decrypt with any other value fails at KMS. (The field exists on KMS's encrypt and decrypt requests; checking its
  exact name in the client version locked is the builder's first step: section 10.)
- Integrity: send and check KMS's CRC32C fields, as Google's samples do.
- Decrypt uses the row's `kms_key_name` and refuses when it differs from `KMS_KEY_NAME` (a configuration drift,
  logged by reason only). Rotation by key version stays safe: the key name does not change.
- Errors: `NotConfigured` (no `KMS_KEY_NAME`), `KeyStoreError(reason)`; raised with no chain, no KMS message.
- Lazy client with `set_kms_client` (lifted). A deadline on each KMS call (a few seconds), so a slow KMS cannot hold a
  turn.

### 4.2 Endpoints (`api/claude_key.py`, on `api_router`)

| Method and path | Does | Returns |
|---|---|---|
| `GET /api/me/claude-key` | Reads the row's columns, never `encrypted_key` (column-explicit query) | `available`, and when a key is saved: hint, saved date, on/off, preset, cap, state, reason and time of the mark |
| `PUT /api/me/claude-key` | Refuses Admin keys by prefix; checks the key (4.3); encrypts; inserts or overwrites in one statement (the lifted race handling); state "working" | the status |
| `PATCH /api/me/claude-key` | Switch, preset, cap; validated; never touches the key | the status |
| `POST /api/me/claude-key/check` | Try again: decrypts, checks, sets or clears the mark | the status |
| `DELETE /api/me/claude-key` | Deletes the row; a running turn finishes with the key it holds | `{"saved": false}` |

- The key field is a secret type; a custom handler for this router's validation errors returns a fixed body that never
  quotes input.
- Rate limit: at most a few checks per account per ten minutes (save and try again together). No limiter exists in the
  API today (searched `api/`), so this is a small one of our own; per instance is enough with two instances and
  invite-only sign-up. Builder's call on the numbers.
- Refusal messages are the mock-up's: "Anthropic did not accept this key.", "This is an Admin key. Create a normal API
  key.", "This key covers a whole organization. Create one for a single workspace." Nothing is saved.

### 4.3 The check call (`agents/claude_key_check.py`)

- One free call that proves the key works: listing models (spec appendix E). No paid call, so credit is not checked;
  Settings says so.
- Built like the turn's client (explicit key, empty headers, `trust_env=False`, no SDK retries, OpenTelemetry off,
  `ANTHROPIC_LOG` refused), with a door of its own that opens only the model list. The turn's facade stays as it is:
  `models` remains shut there (`claude_client.py:100`).
- Errors map through the shared `error_kind` (`claude_client.py:144`). A 401 is "not accepted", 403 "not allowed".
- Whether the model list catches an organization-scoped key is not known (section 10). If it does not, the first turn
  catches it, and S3 maps that failure to a key kind so the key is marked.

### 4.4 The secret type

`ReaderKey` wraps the plaintext. `__repr__` and `__str__` give `ReaderKey(***)`; pickling and copying raise; one method
returns the value, called only where a client is built. Pydantic's `SecretStr` is already available and may be used for
the request field.

### 4.5 Who may decrypt, and when

Only the Claude web backend's reader branch, at the start of that reader's own turn, and the Try-again endpoint for that
reader. Enforced by the S1 import guard and by passing the key as an argument only. Jobs, enrichment handlers, MCP
tools and the eval never decrypt.

### 4.6 The migration (S1)

On `user_credentials` (empty in production as far as the code shows: nothing on main writes it; the runbook's
pre-check counts its rows read-only and refuses on any):

Every column is nullable with no default, so the migration is additive and changes the catalog only; the code reads
an empty value as the default in the third column. (Amended 31 Dec: the first draft had `NOT NULL` with defaults.)

| Column | Type | Empty reads as |
|---|---|---|
| `key_hint` | `VARCHAR(4)` | no hint |
| `enabled` | `BOOLEAN` | off |
| `preset` | `VARCHAR` | `balanced` (decision 4) |
| `daily_cap` | `INTEGER` | 30; a check constraint allows 1 to 200 when set (decision 5) |
| `status` | `VARCHAR` | working |
| `status_reason` | `VARCHAR` | none (an error kind when set) |
| `status_at` | `TIMESTAMPTZ` | none |

On `usage`: `turn_id UUID` nullable, mapped deferred with `FetchedValue` like the cache columns (`db/models.py`, the
`Usage` class), so a row that does not set it is written by an INSERT that does not name it. It is set only on rows
whose key source is `reader`, so every other row's INSERT stays byte for byte. An index on
`(user_id, created_at)` where `key_source = 'reader'` is the builder's call; the existing `ix_usage_user_id` may be
enough at this volume.

---

## 5. Routing

### 5.1 What changes in `web_route`

Today (`routing.py:143-191`): list unset, or the reader not on it, is Gemini; on the list, the app's key with the
preset from `CLAUDE_WEB_PRESET`, or `unavailable` with a reason. It reads only the environment, and it imports nothing
of the Claude route when the list is empty (a fresh-process test measures it).

Stage 5 puts one step in front of the list, and only when the own-key feature is on (section 6.4):
read the reader's `anthropic` row's columns (one primary-key lookup, never `encrypted_key`) and today's own-key count.

### 5.2 The order

| # | Condition | Route | Offer |
|---|---|---|---|
| 1 | Feature off (`CLAUDE_OWN_KEYS` unset) | Exactly stage 4 (rows 6 to 8) | as today |
| 2 | No row, or the row switched off | Rows 6 to 8 | as today |
| 3 | Row on, marked "not working" | Stops at routing with the stored kind, no Anthropic call (decision 2) | "Answer with the standard model" and "Open Settings" |
| 4 | Row on, working, today's own-key turns at the reader's cap or at 200 | Stops at routing, kind `daily_cap`, no Anthropic call (decision 2) | "Answer with the standard model" and "Open Settings" |
| 5 | Row on, working, under the cap | `Route("claude", "reader", models=<the row's preset>)` | on failure, ADR-148 |
| 6 | Not on the allow-list | Gemini (`GEMINI_CHOICE`) | none |
| 7 | On the list, stage 4's route usable | `Route("claude", "app", ...)` | ADR-148 |
| 8 | On the list, not usable | `unavailable` (stage 4's reasons) | ADR-148 |

Faults: a fault before the row is read is row 6 for an ordinary reader (a routing fault must never cost an ordinary
reader the turn, `routing.py:21-22`). A fault after a row was found switched on (for example the own-key count fails)
is `unavailable` with a new reason, `key_state`: the reader's key is never used uncounted, and no other model answers
silently. Note the difference from `budgets.chat_turn_allowed`, which fails open (`budgets.py:75-77`): the cap
protects the reader's money, so it fails closed.

### 5.3 The allow-list stays

Stage 4's route stays for accounts on the list that have no key switched on: it is how the owner tests on the app's
key (decision 3). The list does not gate the own-key feature: there is no pilot phase, and the feature is off or on for
every account. A reader's own key switched on always wins,
so the owner's own turns on his own key are `reader` rows, and switching his own key off returns him to the app's key,
not to Gemini. Retiring stage 4's route is a later decision, on the owner's word.

### 5.4 `key_source = reader`

Set on the route (row 5). It flows as it does today: usage rows (`_meter`, `claude_chat.py:305`; ADK's runner), the
stored reply's `key_source` (`turn.answered_by`), the label "..., your key" (`replyModel.ts`). S3 adds it to the user
message of the same turn too, so the free count can leave the turn out without a join (the `key_source` column on
`messages` exists since `e8f9a0b1c2d3`).

### 5.5 The mark, the cap and the free limit

- **The mark.** Set after a turn on the reader's route fails with `key_invalid`, `key_no_permission`, `no_credit` or
  `spend_limit` (before or after a tool), with the kind and the time. Never for `rate_limited`, `provider_busy`,
  `provider_error`, `call_ceiling`, `refused` or `unavailable`: those say nothing about the key. Written in its own
  short session after the stream's error frame, failing open (a failed write costs only the mark). Cleared by a
  successful Try again in Settings, by a successful turn, or by Replace. The key is never deleted by the app (owner,
  16 Dec).
- **The cap.** `count(DISTINCT turn_id)` over today's `reader` usage rows (spec appendix J), compared with the row's
  `daily_cap` and with Shelfwright's bound of 200. At either, the message stops at routing and asks (row 4, decision
  2): no Anthropic call, nothing stored; "Answer with the standard model" sends it again as a chosen standard turn,
  which counts toward the free limit like any. A new kind, `daily_cap`, joins `turn.OFFER_KINDS`. A turn counts once
  one of its calls has returned. Residuals: a call
  cut off before it returns writes no row; two turns started at cap minus one both run (the reader set a soft cap;
  Anthropic's spend limit is the hard stop, which Settings says).
- **The free limit.** Own-key turns do not count toward the tier's daily chat limit (spec section 6): the count leaves
  out user messages whose `key_source` is `reader`. A chosen standard turn counts as any turn (ADR-148). The `byok`
  tier is not given for a Claude key.
- **The order at the endpoint** becomes: route, then the budget for that route, then the stream (spec appendix J). An
  own-key route skips the tier's limit; every other route gets it with its 429 before the stream, as today. Today the
  limit runs first (`api/main.py:665-670`); for a reader without a key the result is the same, and a test pins that.
- **Owner's decision 1 of 16 Dec** ("answer on the standard model ... only within the reader's free turns") no longer
  applies: ADR-148 replaced the in-turn fallback. The reader who presses "Answer with the standard model" spends one
  free turn, as any reader does.

### 5.6 Stop-and-ask for a reader's own key

ADR-148 holds as written. Two additions:

- The error frame carries `key_source` when the route's key is the reader's (ADR-148's residual: "a 'your key' wording
  would need the key source on the event").
- For a reader's key refused by Anthropic (the four key kinds), for row 3 (a marked key) and for row 4 (the daily
  cap), the block offers "Open Settings" in place of "Try again": trying again cannot help until the reader changes
  something. One rule everywhere (decision 2): no model other than the reader's answers without the reader's press for
  that message.

Sentences that change (reader's key only; the app key's stay byte for byte):

| Kind | Offered (before any tool, or at routing) | Partway (after a tool) |
|---|---|---|
| `key_invalid` | Claude could not answer this message: Anthropic did not accept your Claude key. | Anthropic did not accept your Claude key, so the Librarian had to stop partway through this reply. |
| `key_no_permission` | Claude could not answer this message: your Claude key is not allowed to do this. | Your Claude key is not allowed to do this, so the Librarian had to stop partway through this reply. |
| `no_credit` | Claude could not answer this message: Anthropic says your Claude key has no credit left. | Anthropic says your Claude key has no credit left, so the Librarian had to stop partway through this reply. |
| `spend_limit` | Claude could not answer this message: your Claude key has reached its spend limit. | Your Claude key has reached its spend limit, so the Librarian had to stop partway through this reply. |
| `daily_cap` (at the reader's cap or Shelfwright's 200) | Claude did not answer this message: your Claude key has reached its daily limit. | not reachable |
| `unavailable` with reason `key_state` or a KMS failure | Claude could not be started for this message: your key could not be read just now. | not reachable |

The rest (`rate_limited`, `provider_busy`, `provider_error`, `call_ceiling`, `refused`, the generic one) keep their
words: they are about Anthropic, not whose key. Final wording is the owner's at the screenshots.

---

## 6. Infrastructure: what is the owner's

Nothing here is done by an assistant. Each step is the owner's, on his word for that step.

| # | Step | Why it needs him | Runbook |
|---|---|---|---|
| O1 | Decide the dependency (section 7) | His rule: a new dependency after pros and cons | this plan; his reply on #192 |
| O2 | Run the S1 migration on production: back up, pre-check (read-only, refuses on any other state, counts `user_credentials` rows), upgrade, read back, health of the previous image, then merge S1 | A production change | `docs/runbooks/own-claude-key-migration.md` (S1) |
| O3 | Create the key ring and key: `infra/14-kms.sh` (`gcloud kms keyrings create`, `gcloud kms keys create ... --purpose=encryption`) | Creates infrastructure in his project | `docs/runbooks/own-claude-key-switch-on.md` (S6) |
| O4 | Grant `roles/cloudkms.cryptoKeyEncrypterDecrypter` on that key alone to `librarian-api-runtime` | IAM | same |
| O5 | Set the repo Variable `CLAUDE_OWN_KEYS=enabled` and deploy; the deploy then sets `KMS_KEY_NAME`, and the feature is on for every account | A deploy setting | same |
| O6 | Before any reader is told: paste his own key in Settings in production, chat on it, read the `chat_route` lines and the usage rows (counts only), compare with Anthropic's console | Spends his money; the spec's gate before any other reader is told | same |
| O7 | Tell readers | His announcement | same |

### 6.2 What IAM can and cannot do here

The API service's runtime account also serves the enrichment handlers: Cloud Tasks call the same service
(`deploy.yml:263`: `ENRICH_TARGET_BASE_URL` is the service's own base URL, and the handlers live in `api/internal.py`). So IAM can limit decrypt to the API service, not
to the chat inside it. The jobs run as accounts of their own (`infra/00-config.sh:64`) and get no grant. Inside the
service the rule is code: the S1 import guard and the argument-only key.

### 6.3 Switching off

Unset the Variable and deploy: `KMS_KEY_NAME` is gone, Settings hides the section, routing reads no row, every reader
is back on stage 4's behaviour. Stored rows stay (only a reader's Remove deletes a key). Disabling the KMS key version
makes every stored key unreadable at once, for an emergency.

### 6.4 The gate in the deploy

`CLAUDE_OWN_KEYS` has two states (decision 3). Unset, or any value but `enabled`: the deploy's flags are today's
byte for byte, `KMS_KEY_NAME` is absent, and the feature is off for every account. `enabled`: `KMS_KEY_NAME` is set
and the feature is on for every account. Nothing reads the allow-list for it. Between O5 and O7 the section is
visible to any signed-in reader who opens Settings; the gate before readers use it is that they have not been told,
which the owner accepted. The key ring's resource name is built from `vars.GCP_PROJECT_ID`, as the parked deploy did;
it is not a secret.

---

## 7. The new dependency: `google-cloud-kms`

The owner's decision. Read for this: `uv.lock` (not resolved or installed), the parked branch's `pyproject.toml`
(`google-cloud-kms>=2.24`), the design's check on PyPI (3.19.0 on 16 Dec), and Context7's copy of Google's Python
client repository.

| | `google-cloud-kms` (recommended) | KMS over REST with `google-auth` | Envelope with a key from Secret Manager |
|---|---|---|---|
| New packages | One, `google-cloud-kms`. Its dependencies are Google's usual client set: `google-api-core[grpc]`, `google-auth`, `grpcio`, `proto-plus`, `protobuf`, `grpc-google-iam-v1`. All six are in `uv.lock` today, at the versions `google-cloud-tasks` already pulls (`uv.lock:2100-2110`). **Not confirmed by `uv lock`**: the builder runs it and reads the lock diff. | None (`google-auth` 2.63.4 and `requests` are in the lock) | None (`cryptography` 50.0.2 is in the lock) |
| Code of ours | About 40 lines around two calls | About 120: token refresh, the two REST calls, base64, CRC32C, retries and timeouts, error mapping | About 80 crypto lines, plus fetching and caching the master key |
| Safety | Google's client; additional authenticated data and CRC32C as documented fields; every decrypt is an audited KMS call | The same KMS guarantees, but our own HTTP code on the path of every own-key turn; mistakes in retries or error text are ours | Weakest: the master key sits in every instance's memory and environment; no record of each decrypt; a leak of one secret exposes every stored key; no per-call revocation |
| Maintenance | Releases often; the lock will move; Apache-2.0 | Ours forever; the REST API is stable | Ours; rotating the master key means re-encrypting every row |
| Size | One wheel of a few MB in the image; gRPC is already there through `google-cloud-tasks` | none | none |
| Fit | The parked code and tests were written against it; the design chose it (approach 4a, owner's decision 2) | The design's option b | The design's option c |

Decided (31 Dec): `google-cloud-kms`. Against it: one more Google client for two calls, and a lock that moves with
Google's releases. The lock's diff goes to the owner with S1.

---

## 8. Not in scope

| Item | Where it goes |
|---|---|
| OpenAI keys (the issue's first paragraph names them) | #191. The design is Claude only (spec "Non-goals"). The store's `vendor` column leaves room. |
| Paid tiers, Ko-fi, the `byok` tier for Gemini keys | The monetization work, parked (#100, #157). This plan never sets the `byok` tier. |
| The eval on readers' keys | Never. The eval runs on the owner's key from its environment. |
| A usage or cost page for the reader | Spec "Non-goals". Settings shows estimates only. |
| Showing the Explorer's search sources | Owner's decision 7 of 16 Dec: not at first. |
| Retiring stage 4's app-key route | Later, on the owner's word. |
| Scouts, enrichment, embeddings on the reader's key | Spec "Non-goals": they stay on Shelfwright's Gemini key. |

---

## 9. Decisions (were the questions, answered 31 Dec 2026)

| # | Question | Decision |
|---|---|---|
| 1 | The dependency | `google-cloud-kms`; its lock diff is shown with S1. |
| 2 | A key marked "not working", and the reader's daily cap | Both stop the message and ask ("Answer with the standard model", "Open Settings"), with no Anthropic call. No label-only answer anywhere: no model other than the reader's answers without the reader's press for that message. The Settings copy changes to say so (S4). |
| 3 | Who sees it first; does stage 4's route stay | No pilot: `CLAUDE_OWN_KEYS` unset is off for everyone, `enabled` is on for everyone. The owner uses his own key before readers are told. Stage 4's app-key route stays for his testing; a reader's own key, when on, wins. |
| 4 | Presets and the default | As the mock-up: Economy and Balanced offered, Best shown as coming later; default Balanced. |
| 5 | Limits | Own-key turns outside the free daily limit; Shelfwright's bound 200 own-key turns a day; the reader's cap 1 to 200, default 30. |

---

## 10. Not verified

- **Anthropic's model list for an organization-scoped key.** Whether listing models fails for a key scoped to a whole
  organization, as sending a message does (spec appendix G). Not known; S2 and S3 handle both cases.
- **Key prefixes.** The Admin prefix (`sk-ant-admin`) comes from the SDK skill's reference text, not a page read here;
  the owner's personal key begins `sk-ant-usr` (spec appendix E). The check judges no key by prefix except to refuse an
  Admin key.
- **The HTTP status of "no credit",** and whether a rejected request is free (spec appendix G).
- **Whether listing models works for all three key kinds** (personal, service account, workspace).
- **KMS details in the locked client:** the exact field names for additional authenticated data and CRC32C in the
  version `uv lock` would choose, and its dependency list. Read from Context7's constraint files for Google's sibling
  packages and from the design's PyPI check, not from a resolved lock.
- **KMS latency and price** per decrypt, on the path of every own-key turn.
- **FastAPI's 422 body:** whether it quotes the submitted key. Treated as a leak until the S2 test shows otherwise.
- **That `user_credentials` is empty in production.** The code shows no writer; the runbook's read-only pre-check
  counts it.
- **Anthropic's terms** for a third-party app taking its users' keys. Accepted by the owner on 16 Dec (decision 8);
  the feature is withdrawn if Anthropic objects.
- **New Anthropic accounts' rate and ramp limits:** a reader's first turns may be rate limited (spec "Residual risks").
- **PR #460's final shape.** This plan read its head `8dda5edc`; it merged as `b7c93213`. S3 and S5 read main.
- **The state of PRs #275 and #157 on GitHub.** Read from their branches; the GitHub API was rate-limited when this was
  written.
- **No account deletion exists** in the API (searched `api/`), and `user_credentials.user_id` has no `ON DELETE`
  (`c804d02d6fbb_multi_user_foundation.py:92`). The spec's "deleting an account deletes the row" has nothing to attach to yet; a manual delete of
  a user with a key row would fail on the foreign key.
