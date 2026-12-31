# Claude in the Web Chat, behind an Allow-list (stage 4 of the own-key design, GH #190 slice 7) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan slice by slice. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Only the owner's account can have its web chat turns answered on Claude, on a key the owner puts in
Secret Manager, with a label under each such reply, a notice when a turn falls back to Gemini, and a typed error
when a turn fails. With the allow-list empty, or the key absent, every reader gets exactly what they get today.

> **31 Dec 2026, after the five slices merged: the fallback is replaced by ADR-148.** The owner: "190 web: a failed
> first call stops and asks including your advice to stop mid-turn." A failure before any tool (and a listed account
> whose route cannot be used at routing time) stops the turn: the error event carries the kind and
> `"offer": "standard_model"`, and the reader gets "Try again" and "Answer with the standard model". The second sends
> the message again with `standard_model: true`; that turn runs on Gemini from the start and is stored with the kind
> as `fallback_reason`. The `notice` event, `TurnPlan.fallback`, `RouteChoice.fallback`, `FALLBACK_KINDS` and
> `_OnceLibrarian` are gone. Where S2, S5 and section 5 below say "falls back" or "notice", read ADR-148's table.

**Architecture:** The Claude route that the eval uses today (ADK's `AnthropicLlm` on a pinned, guarded client
built per turn, ADR-139, ADR-141) is opened by the web endpoint for an allow-listed account. A new routing step,
`chat/routing.py::web_route`, decides the route before the stream starts and fails closed to Gemini on anything
unusual. The route carries the Claude models of the turn (never the key), because the agents' model settings
(`LIBRARIAN_MODEL`) hold Gemini ids in production. The fallback lives in `run_turn`, the driver the endpoint and
the eval share (appendix J). The label and fallback reason are stored on the assistant message (four nullable
columns, one migration). The frontend shows them; that slice needs screenshots before merge.

**Tech Stack:** Python 3.11, google-adk 2.17.1, anthropic 2.25.0 (already locked), FastAPI SSE, SQLAlchemy 2.0,
Alembic, React + vitest, pytest, ruff, uv. No new dependency.

**Spec:** `docs/superpowers/specs/2026-12-16-own-claude-key-design.md`, "Staged delivery", stage 4; sections 5, 6
and 7; "Security and privacy"; "Testing strategy"; appendices C, H, J and K. Where the spec and the code disagree,
the code and ADR-139 / ADR-141 win (the spec's own Claude loop was replaced by the ADK route on 29 Dec).

**Issue:** #190, slice 7. Stage 5 (#192: the reader's own key, the key store, Settings) is out of scope; nothing
here rebuilds or redesigns what the record on #192 (issue comment 8236003032) lists.

**Status of this document:** written read-only on 31 Dec 2026 from `main` at `a8851363`. Nothing was run; every
statement about the code is from reading it, with the file and line.

---

## 1. What exists, and what is missing

### Usable as it is

| Piece | Where | Notes |
|---|---|---|
| The route contract | `chat/backend.py:60-73` (`Route`), `:76-93` (`TurnRequest`), `:122-146` (`ErrorKind`, `ERROR_KINDS`), `:149-182` (`ChatBackendError` with `tools_ran`) | `key_source` is already `"app" \| "reader"`. |
| A registry that imports lazily and builds a backend per call | `chat/backend.py:187-231` | Only `gemini` is registered (`:187-189`). |
| The Claude backend | `agents/claude_chat.py:415-552` | `open` checks route, key (`CLAUDE_CHAT_API_KEY`, `:85`, read at `:456`) and models; `asend` builds one async and one sync client per turn and closes both in a `finally` (`turn_clients`, `:135-164`, the async close shielded), also on failure and cancellation; Claude failures become `ChatBackendError(kind, tools_ran=...)` raised outside the handler (`:549-552`). |
| The guarded client | `agents/claude_client.py:199-248` | Explicit key and address, environment headers wiped and checked, `trust_env=False`, SDK retries off, one retry of ours, a 60 s deadline per call, no stream, `ANTHROPIC_LOG` refused (`:251-259`), content log lines filtered, SDK OpenTelemetry off (`:238`). Errors wrapped as `ClaudeCallError(kind, status, detail)` with no chain (`:172-196`); kinds by `error_kind` (`:144-169`). |
| The Explorer and the search for books on Claude | `agents/claude_explorer.py:28-66`, `agents/claude_helper.py:430-447` (`serving`, `run`), ADR-141 | A helper failure becomes a `problem` in the tool's result; the turn goes on. |
| Thinking kept out of the reply | `agents/runtime.py:99-104` | Thought parts are dropped. |
| Usage rows with vendor, key source and cache counts | `core/usage.py:67-126`; `metering.metered_runner(vendor=, key_source=)` used at `claude_chat.py:372-379`; Explorer meter `claude_chat.py:287-304` | Rows are `vendor="anthropic"`, `key_source` from the route. Production is migrated to `d7e8f9a0b1c2` (cache and search columns). |
| Budgets that ignore Claude rows where they should | `core/budgets.py:48-59` (grounded budget counts only grounded model names on `app` rows), `:33-45` and `:62-77` (the chat limit counts stored reader messages) | No change needed for stage 4 (section 3.6). |
| Cancellation when the reader leaves | `chat/stream.py:98-105` | The turn task is cancelled; the Claude clients close in `turn_clients`'s `finally`. |
| The frontend ignores events it does not know | `frontend/src/api/client.ts:739-776` | So the backend can add `notice` and `answered_by` events, and a `kind` field on `error`, before the frontend reads them. |
| A reply label already designed and approved | PR #275 (draft, branch `mock/192-own-key-settings`): `frontend/src/components/ReplyModelLabel.tsx` and its test | Look approved on 28 Dec. Lifted, not redrawn, and only that component (not `ClaudeKeySettings`, which is #192's). |
| The opt-in pattern for secrets in the deploy | `.github/workflows/deploy.yml:176-181`, `:249` (`ACCESS_REQUEST_SECRETS == 'enabled'`) | A `--set-secrets` entry for a secret that does not exist fails the deploy, so new secrets are referenced only when a repo Variable says so. |
| The startup migration guard | `db/migration_guard.py` | New code refuses to start on a schema behind its head; old code serves on a newer schema. |

### Missing

1. **No way for the web app to choose Claude.** `plan_turn` fixes `GEMINI_APP_ROUTE` (`chat/turn.py:101-102`); the
   registry has no `claude` entry; two tests pin that (`test/unit/test_claude_chat.py:554-572`, `:649-667`).
2. **A model-setting collision.** The Claude route picks each agent's model with `claude_models.resolve(os.environ)`
   (`claude_chat.py:167-173`, `core/claude_models.py:36-57`), which reads `LIBRARIAN_MODEL`, `ANALYST_MODEL`,
   `CRITIC_MODEL`. Production sets `LIBRARIAN_MODEL=gemini-3.5-flash-lite` (`deploy.yml:250`), which `resolve` refuses
   by name. So the web route, opened as the eval opens it, would fail on every turn. The search's helpers read the
   same rule (`ideas/analyst.py:75`, `ideas/critic.py:283`, `ideas/web.py:39`).
3. **No fallback.** `run_turn` (`chat/turn.py:119-198`) has no notice event and no second open.
4. **No typed error in the stream.** `sse_turn` sends one fixed sentence for every failure (`chat/stream.py:88-93`).
5. **Kinds the route cannot produce yet.** `refused`: ADK maps Claude's `refusal` stop to `FinishReason.SAFETY` and an
   empty response (`google/adk/models/anthropic_llm.py:434`, `:480-500`), which becomes `"(no response)"`
   (`runtime.py:105`). `call_ceiling`: the web runner sets no `RunConfig`, so ADK's default of 500 calls applies,
   and ADK's `LlmCallsLimitExceededError` leaves the Claude backend raw (`claude_chat.py:28`). There is no turn
   deadline on web chat.
6. **Client build failures are raw.** `make_async_client` raises `ValueError` (for example `ANTHROPIC_LOG` set) inside
   `asend` before any request; it reaches the reader as the generic error, with no fallback.
7. **No storage of who answered.** `Message` (`db/models.py:408-424`) has no provider, model, key source or fallback
   reason; `transcript.append_message` (`chat/transcript.py:290`) has nowhere to put them.
8. **No conformance harness for Claude.** `test/unit/test_chat_backend_conformance.py:59` has `HARNESSES =
   [GeminiHarness]`; items 11 (no secret in a failure) and 12 are skipped on Gemini (ADR-101). The spec's "proven safe
   by the conformance suite" needs `conformance_claude.py`.
9. **No SDK warm-up at startup.** ADR-101's note: a second backend's SDK import would otherwise land on the event loop
   on a cold instance's first Claude turn. It must happen only when the allow-list is in use, so an empty list keeps
   the process exactly as today.
10. **The deploy has no place for the key or the list.**

---

## 2. Decisions this plan makes (settled from the spec, the records and the code)

Quoted where the owner decided.

- **Who may fall back, and when.** Owner's decision 1, 16 Dec: *"A key rejected on this very turn: (a). Answer on the
  standard model with a notice, only within the reader's free turns for the day."* Section 5: *"b when the key itself
  fails as the turn starts; stop and say so when a turn fails part-way. The line is 'has any tool run'."* Appendix J:
  *"When the kind is a key failure, `tools_ran` is false and the plan allows a fallback, `run_turn` [...] sends a
  notice event, opens the Gemini backend with the same request and carries on. [...] In every other case the turn
  ends with an error event that carries the kind. The eval's route allows no fallback."* In stage 4 the endpoint has
  already applied the daily chat limit to this very turn before the stream starts (`api/main.py:655-658`), and a
  fallback turn stores one reader message, so "within the free turns" holds by construction. Appendix C adds
  `rate_limited` at turn start to the kinds that fall back.
- **"Not working" marking is #192's.** The spec marks a reader's failed key "not working". Stage 4 has no key row: the
  app key's failure is reported on each turn, and nothing is stored about the key.
- **`key_source = "app"` on the owner's Claude turns.** Appendix J: *"eval runs and stage 4 turns on the owner's key
  are `app` with vendor `anthropic` and never count toward a reader's bound."*
- **Ceilings.** Section 6's in-turn ceilings were written for a reader's key; on the owner's key the same ceilings
  bound a runaway turn and keep a Claude turn inside Cloud Run's request deadline (300 s, the default: `deploy.yml`
  sets no `--timeout`). This plan applies, on the Claude web route only: 30 model calls per ADK invocation
  (`RunConfig.max_llm_calls`) and 240 s for the whole turn. Gemini web chat keeps none (the spec: *"giving Gemini the
  same ceilings is a separate decision"*). The token ceilings are not built: the per-call `max_tokens` floor and the
  30-call ceiling bound output, and usage rows measure input.
- **The usage `turn_id` column is not added here.** Appendix J placed it in stage 4's migration for #192's daily cap;
  PR #427 deliberately left it out. Stage 4 does not need it and #192 needs a migration of its own (reader settings),
  so it goes there. Nothing here makes it harder.
- **Fallback notice must be visible before the owner uses the route.** The spec's anti-goal, *"A fallback nobody was
  told about"*, means the allow-list is filled only after the frontend slice (S5) is merged. The backend slices merge
  dark before that.

---

## 3. The allow-list and the key's path

### 3.1 Settings

| Name | Where it comes from | Holds | Unset or blank |
|---|---|---|---|
| `CLAUDE_WEB_ALLOWED_USERS` | Secret Manager secret `librarian-claude-web-allow`, mounted as an env var | Comma-separated Shelfwright account ids (`users.id`, UUIDs) | nobody: every turn on Gemini |
| `CLAUDE_CHAT_API_KEY` | Secret Manager secret `librarian-claude-chat-key`, mounted as an env var (the name the Claude route already reads, `claude_chat.py:85`) | The owner's Anthropic API key | no Claude turn for anyone |
| `CLAUDE_WEB_PRESET` | env var, set by the deploy only when enabled, from the repo Variable `CLAUDE_WEB_PRESET` | One of the owner's three presets (decision 4, 16 Dec): `economy`, `balanced` or `best`, surrounding whitespace stripped (a pasted newline is fine), then the lower-case name exactly: `Best`, `BALANCED`, `economy,best` or a zero-width character refuse; the table is `core.claude_models.PRESETS`, which #192's Settings choice will use too | `economy` (the only preset run on this route so far; the design's default, Balanced, waits for the comparison) |
| `CLAUDE_WEB_SECRETS` | repo Variable (not a runtime setting) | `enabled` mounts the two secrets and sets `CLAUDE_WEB_PRESET` | the deploy's flags are byte-identical to today's |

The presets (corrected on 31 Dec at the owner's word; the first draft had one model for all roles):

| Preset | Librarian | Analyst | Critic | Explorer |
|---|---|---|---|---|
| economy | Haiku 5.5 | Haiku 5.5 | Haiku 5.5 | Haiku 5.5 |
| balanced | Sonnet 5.5 | Haiku 5.5 | Sonnet 5.5 | Haiku 5.5 |
| best | Opus 5.5 | Haiku 5.5 | Opus 5.5 | Haiku 5.5 |

The design names only the Librarian and the Critic for Best; its Analyst and Explorer stay as in Balanced. A leftover `CLAUDE_WEB_MODEL` (the first draft's setting) is ignored: it no longer exists.

Not an `ANTHROPIC_*` name anywhere (the SDK reads those itself). `CLAUDE_THINKING`, `CLAUDE_PROMPT_CACHE`,
`CLAUDE_MAX_OUTPUT_TOKENS` stay unset in production (thinking off where the model allows, caching on, the floor).
`ANTHROPIC_LOG` must never be set: the client refuses to build while it is.

### 3.2 How identity is matched, with no email in configuration or logs

- The list holds **account ids**, never emails or Firebase uids. The id compared is `AuthenticatedUser.id`
  (`api/auth.py:42-46`), resolved from the verified Firebase token by the auth dependency; nothing from the request
  body is consulted.
- The list lives in **Secret Manager**, not in a repo Variable: the repo is public and Actions logs of a public repo
  are readable by anyone, and `--set-env-vars` values appear in those logs. A `--set-secrets` entry shows only the
  secret's name.
- The owner fills the secret from a read-only query piped straight into `gcloud`, so the id is never printed (section
  7, step O3).
- **Logs:** routing never logs the list, an entry, or the reader's id. It logs one INFO line per Claude-routed turn,
  `chat turn on claude (allow-listed)`, and WARNING lines that name a reason and a count only (for example
  `CLAUDE_WEB_ALLOWED_USERS has 1 entry that is not an account id; the list is ignored`).

### 3.3 Where it is read

`chat/routing.py` (new, standard library plus `chat.backend` and `core.claude_models`), called by the endpoint
before `plan_turn`, per turn (an env read and a parse of a short string; cheap):

```python
@dataclass(frozen=True)
class RouteChoice:
    route: Route                  # GEMINI_APP_ROUTE, or Route("claude", "app", models=...)
    fallback: Route | None        # GEMINI_APP_ROUTE on a Claude route; None otherwise
    unavailable: str | None       # for an allow-listed account that got Gemini: "no_key", "settings", "warm_failed"

def web_route(user_id: UUID) -> RouteChoice: ...
```

`api/main.py::chat` passes `choice.route`, `choice.fallback` and `choice.unavailable` to
`plan_turn(..., route=, fallback=, unavailable=)`. `plan_turn`'s defaults stay `GEMINI_APP_ROUTE`, `None`, `None`,
so the eval (`evals/runner.py:645`, which calls `plan_turn(user_id)` and then `eval_plan`) is unchanged.

### 3.4 How it fails closed

`web_route` is one `try` whose `except Exception` returns Gemini (logged by class name only). In order:

1. List unset or blank: Gemini, `unavailable=None`, no log. **This is today's path for every reader.**
2. Any entry that is not a UUID (after stripping spaces; case-insensitive; braces or `urn:uuid:` refused): the
   **whole list** is ignored for this turn: Gemini for everyone, one WARNING with the count. A typo cannot widen
   access; it can only switch Claude off.
3. The reader is not in the list: Gemini, `unavailable=None`, no log. For such a reader nothing about Claude is read:
   not the key, not the models.
4. The reader is in the list but `CLAUDE_CHAT_API_KEY` is unset or blank: Gemini, `unavailable="no_key"`. Only its
   presence is read here (`bool(value.strip())`); the value is not kept in the route, the plan or anything else.
5. In the list, but `CLAUDE_WEB_PRESET` names no preset, `ANTHROPIC_LOG` is set, or `CLAUDE_THINKING` /
   `CLAUDE_PROMPT_CACHE` / `CLAUDE_MAX_OUTPUT_TOKENS` would make `ClaudeChatBackend.open` refuse: Gemini,
   `unavailable="settings"`, a WARNING naming the setting, never its value.
6. In the list, but the startup warm-up failed (3.5) and a second try on this first listed turn failed too: Gemini,
   `unavailable="warm_failed"`.
7. Otherwise: `Route("claude", "app", models=<the preset's (role, model) pairs>)`, `fallback=GEMINI_APP_ROUTE`.

For cases 4 to 6 the owner gets a Gemini reply with a label saying Claude was not available (S4, S5). Other readers
never see a label.

### 3.5 The key's path, and the client's lifecycle in a web turn

1. Cloud Run resolves `librarian-claude-chat-key:latest` into `CLAUDE_CHAT_API_KEY` when an instance starts (as
   `GEMINI_API_KEY` today).
2. Startup (`api/main.py` lifespan, `:96`): only when the list parses non-empty AND the key is present,
   `claude_chat`, `google.adk.models.anthropic_llm` and `anthropic` are imported in a worker thread
   (`asyncio.to_thread(importlib.import_module, ...)`), so the SDK import never lands on the event loop. A failure
   is logged by class name and sets a process flag (`warm_failed`); startup never fails because of it. With the list
   empty nothing is imported (fresh-process test).
3. `plan_turn` builds the plan with the route (no key in it).
4. `run_turn` opens through `api.main._open_conversation` → `chat.backend.open_backend` → `get_chat_backend("claude")`,
   a **new** `ClaudeChatBackend()` per turn (`chat/backend.py:197-216`). `open` reads the key from the environment
   (`claude_chat.py:456`) into the conversation object (`_api_key`, out of `repr`).
5. `ClaudeConversation.asend` builds the turn's two clients inside `turn_clients` and closes both in its `finally`
   (`claude_chat.py:135-164`, `:523-548`). The clients exist only inside `asend`; the backend object holds no client;
   two turns (of one reader or two) never share one. This is ADR-139's "one guarded client per turn, closed when the
   turn ends, never shared".
6. **On cancel (the reader leaves):** `sse_turn`'s `finally` cancels the task (`stream.py:98-105`); the
   `CancelledError` unwinds `asend`; `turn_clients` closes the sync client and awaits a shielded async close. No
   fallback is opened (cancellation is not a `ChatBackendError`). Residual (ADR-139 step 4): a helper request already
   in flight in a worker thread on Linux runs on until its own read timeout (up to 45 s), billed, with no usage row.
7. **On a timeout:** one call's deadline (60 s, `CALL_SECONDS`) becomes `ClaudeCallError("provider_error",
   detail="deadline")` → a typed error. The new whole-turn deadline (240 s, `asyncio.timeout` around the run inside
   `asend`) cancels the run, closes the clients the same way, and is raised as `ChatBackendError("call_ceiling")`.
8. **On Cloud Run's request deadline (300 s):** Cloud Run closes the connection; Starlette sees the disconnect and the
   generator is closed, which is path 6. The 240 s turn deadline is meant to end a Claude turn first with a typed
   error. Not verified on Cloud Run (section 9).
9. `run_turn`'s own `finally` calls `conv.close()` (a no-op on Claude, `claude_chat.py:554-555`).

### 3.6 Budgets and limits for the owner's Claude turns

- The daily chat limit applies to the owner exactly as today (it counts stored reader messages,
  `budgets.py:33-45`). Route first, then the limit (appendix J) gives the same answer in stage 4, since both routes
  use the same limit. The endpoint keeps its order; `web_route` is called after the 429 check and before `plan_turn`.
- The grounded-call budgets count only grounded model names on `app` rows (`budgets.py:48-59`); Claude ids are not
  among them, so the owner's Claude rows do not consume them. The Gemini embeddings and look-up scouts that a Claude
  turn still makes are counted as today.
- The `byok` tier is set by a `user_credentials` row for vendor `gemini` (`tiers.py:52-62`); nothing here writes one.
- A `db_integration` test pins all three with an `anthropic`/`app` usage row present.

### 3.7 How the key is kept out of every output

| Output | How it is kept out | The test |
|---|---|---|
| Logs | Routing reads only the key's presence; the client refuses `ANTHROPIC_LOG` and filters the content lines; `ChatBackendError` messages are built from kind, status and a word; `sse_turn` logs `exc_info` of a `ChatBackendError` that has no cause and no context | A canary key through the API endpoint: success, every failing kind at the first call and part-way, a fallback, a cancellation, a turn deadline, the startup warm-up, all with the root logger and `anthropic`, `httpx`, `google_adk` at DEBUG; the canary appears in no record's message, args or formatted traceback |
| Errors | Wrapped in the client (ADR-139) and again in the backend, raised outside the handler | The walk of the raised error's attributes, args, cause, context and traceback locals that ADR-139 uses, now on the error `run_turn` raises to `sse_turn` |
| Traces and spans | The client's SDK OpenTelemetry is off (`claude_client.py:238`); production registers no exporter | An in-memory span exporter during the canary turns: no attribute holds the canary |
| Usage rows | `record_llm_call` takes no key | The canary absent from every column of every row |
| Responses | The SSE frames carry the reply, fixed sentences and kinds; the conversation endpoints read the transcript only | The canary absent from every SSE frame and from `/api/conversations/current` |
| The route and plan | `Route` holds provider, key source and models; the plan holds the route | `repr` and `dataclasses.asdict` of the plan and the request contain no canary; a source test that `Route` has no field whose name contains `key` other than `key_source` |

---

## 4. The slices

Each slice is one PR, merged only on the owner's word for that PR, each safe with the allow-list empty. Each adds
its ADR (or an addendum to ADR-139) and its entries in `docs/project_notes/`. After the per-slice review and before
the merge question, an independent adversarial reviewer gets the code with the charter "assume something was missed;
hunt runtime failure modes tests cannot see" (CLAUDE.md rule 8), with the attack list below.

Testing on the build host (corrected 31 Dec at the coordinator's word: the host is short of memory): focused single
test files, one pytest at a time, with `SKIP_DB_TESTS=1` and `PYTHONPATH=src` from the worktree (the shared venv's
path points at the main checkout's `src`); never the full suite locally and never the `db_integration` tests. CI is
the full-suite gate and runs the `db_integration` tests first; the PR's first CI run is a merge gate. `uvx ruff check`
and `uvx ruff format` on the touched files before every commit.

### S1. Routing behind the allow-list, dark (backend)

**Ships**
- `chat/routing.py`: `web_route`, `RouteChoice`, the parse of `CLAUDE_WEB_ALLOWED_USERS`, section 3.4's order.
- `chat/backend.py`: `Route` gains `models: tuple[tuple[str, str], ...] = ()` (no default change for Gemini;
  `GEMINI_APP_ROUTE` equal to today's). `claude` added to `_BACKENDS` (lazy, as `gemini`).
- `core/claude_models.py`: `PRESETS`, `preset_models(name)` and `web_models(settings)` (the preset
  `CLAUDE_WEB_PRESET` names, else Economy; any other value refused); a turn-scoped `ContextVar` (`serving_models`) that `model_of` reads first, so the search's helpers take
  the turn's models without touching `cycle.py` or the Gemini path (ADR-141's rejected alternative stays rejected).
- `agents/claude_chat.py`: `open` accepts any `Route("claude", "app", ...)` (provider and key source compared, not
  the whole route); models from `route.models` when present, else `models()` from the environment (the eval,
  unchanged); `asend` sets `serving_models` for its length, reset before the clients close.
- `chat/turn.py`: `plan_turn(..., route=GEMINI_APP_ROUTE, fallback=None, unavailable=None)`; `TurnPlan` gains
  `fallback` and `unavailable`.
- `api/main.py`: `chat` calls `routing.web_route(user.id)` after the 429 check; the lifespan warm-up of 3.5 step 2.
- A Claude failure in S1 still ends as today's generic error event (fallback is S2); safe because the list stays
  empty until S5.

**Files:** `chat/routing.py` (new), `chat/backend.py`, `chat/turn.py`, `api/main.py`, `agents/claude_chat.py`,
`core/claude_models.py`; tests `test/unit/test_chat_routing.py` (new), `test_chat_turn.py`, `test_claude_chat.py`,
`test_chat_backend.py`, `test/unit/test_api_chat_claude_route.py` (new).

**Tests (written first)**
- Unit, routing matrix: unset, blank, spaces only, one valid id, several, upper case, duplicates, one malformed
  entry among valid ones (all Gemini), braces and `urn:uuid:` (refused), another reader's id, key unset, key blank,
  `CLAUDE_WEB_PRESET` unknown or mis-cased, `ANTHROPIC_LOG` set, a bad `CLAUDE_THINKING`, warm-up failed, an
  exception inside the parse (monkeypatched): each the exact `RouteChoice`, and for a reader not on the list a probe
  that the key setting was never read.
- **The empty-list pin (API):** a scripted Gemini turn through `POST /api/chat` with the list unset, blank, and
  malformed, and with the reader not on a valid list, compared with the same turn with no Claude setting at all: the
  SSE frames byte for byte, the opener called with `GEMINI_APP_ROUTE`, the stored messages, the usage rows, and the
  log records of the turn. Plus the fresh-process measurement extended
  (`test_the_web_app_loads_nothing_of_the_claude_route_in_a_fresh_process`): with the list empty, and with a list but
  no key, no `anthropic` or `agentic_librarian.agents.claude*` module is loaded.
- **The collision regression:** an allow-listed turn on the fake Anthropic transport (`claude_wire.py`) with
  `LIBRARIAN_MODEL=gemini-3.5-flash-lite` and `GEMINI_MODEL` set as in production, for Economy and for Balanced (a
  mixed turn): it opens, every request names its role's model of the preset, and with `CHAT_IDEAS` on the ideas
  Analyst takes the analyst's, the web requests the explorer's and the cycle's Critic the critic's.
- Allow-listed turn: usage rows `vendor="anthropic"`, `key_source="app"`, the conversation id; the clients counted
  open after the turn == 0; two allow-listed turns at once share no client.
- The canary sweep of 3.7 for the success path and the generic-error path.
- The eval unchanged: `eval_plan` and `open_eval_conversation` tests pass untouched; `plan_turn(user_id)` still
  returns `GEMINI_APP_ROUTE`.
- The two pins in `test_claude_chat.py` (`:554-572`, `:649-667`) are changed deliberately in this PR, to: the API
  reaches Claude only through `routing.web_route`; `Route("claude"` is constructed only in `chat/routing.py`,
  `agents/claude_chat.py` and `evals/`; the API imports no `agentic_librarian.evals` and no `claude_chat` at module
  level.

**Must not change:** anything any reader gets with the list empty; `plan_turn`'s default; the eval's route
selection; `agents/services.py`; the Gemini golden turn and declaration snapshots (ADR-101).

**Reviewer attacks:** a path by which a reader not on the list reaches Claude (normalisation, a malformed list read
as partial, the id's source, a cached parse surviving a change, an exception that leaves a half-built choice);
whether anything reads or copies the key value outside `ClaudeChatBackend.open`; whether the eval's behaviour moved;
whether the SDK can be imported on the event loop; the model ContextVar leaking into a later turn or another task;
`Route` equality changes breaking `GeminiChatBackend.open`'s check (`gemini_chat.py:53`).

**Owner action in production:** none.

### S2. Fallback, typed errors and ceilings (backend)

**Ships**
- `chat/turn.py::run_turn`: when `open` or `asend` raises `ChatBackendError` with `kind` in `FALLBACK_KINDS`
  (`key_invalid`, `key_no_permission`, `no_credit`, `spend_limit`, `rate_limited`, `unavailable`) and `tools_ran`
  is False and `plan.fallback` is set: emit `on_event("notice", kind)`, set the turn's `TurnState.provider` to the
  fallback's provider (no tool ran, so nothing in it was used), re-open with `replace(request,
  route=plan.fallback)`, suppress a repeated `("agent", "Librarian")` event, and carry on; the turn records
  `fallback_reason=kind`. Any other `ChatBackendError` is raised as before. A Gemini failure is untouched (ADK raises
  what it raises).
- `chat/backend.py`: one new kind, `unavailable` (the route could not start and sent nothing: the client refused to
  build, or `open` refused its settings). `ERROR_KINDS` and the `ErrorKind` literal together (the drift test).
- `agents/claude_chat.py`, on the web route only (backend arguments, defaults off so the eval is unchanged): a
  `ValueError` from `open` or from building the clients becomes `ChatBackendError("unavailable", tools_ran=False)`;
  `RunConfig(max_llm_calls=30)` handed to the run (an optional `run_config` on `LibrarianConversation`, default None,
  so the Gemini call is the same); ADK's `LlmCallsLimitExceededError` becomes `call_ceiling`; the 240 s whole-turn
  deadline becomes `call_ceiling`; an after-model plugin on the Claude runner flags a `SAFETY` finish (Claude's
  `refusal`), and a turn whose reply is `"(no response)"` with the flag set raises `refused`.
- `chat/stream.py`: a `notice` SSE event (`{"kind": ...}`); the `error` event gains `"kind"` only when the plan's
  route is not `GEMINI_APP_ROUTE`; its `detail` stays today's sentence for everybody (the reader-facing sentences per
  kind are S5's).
- `test/unit/conformance_claude.py`: the Claude harness for the conformance suite, items 1 to 13, with item 11 (no
  secret in a failure) and item 12 run, not skipped; `HARNESSES` gains it. Its own recorders and expectation hooks
  (ADR-101's note: no weakened Gemini assertion).

**Files:** `chat/turn.py`, `chat/stream.py`, `chat/backend.py`, `agents/claude_chat.py`, `agents/runtime.py` (the
optional `run_config`), `test/unit/conformance_claude.py` (new), `test_chat_backend_conformance.py`,
`test_chat_turn.py`, `test_chat_stream.py`, `test_claude_chat.py`, `test_api_chat_claude_route.py`.

**Tests (written first)**
- For each row of section 5, on the fake transport through the API: the SSE frames, the stored messages (once, or
  none), the usage rows, the clients closed, the `notice` or `error` event with its kind.
- Each fallback kind at the first call: the Gemini fake answers, the reply stored once, the stream has `notice`
  then `text` then `done`, exactly one `agent` event.
- The same kinds after a tool call (`tools_ran=True`): an `error` event with the kind, nothing stored, no Gemini
  open.
- `provider_busy` and `provider_error` at the first call: stop with the kind (appendix C), no fallback.
- `rate_limited` that the client's one retry clears: no fallback, the reply stored.
- Cancellation during the Claude call, during the retry pause, during the fallback's Gemini run: no stored message,
  clients closed, no second open after cancellation.
- The 240 s deadline and the 30-call ceiling with a fake clock and a model that never stops: `call_ceiling`,
  nothing stored.
- A refusal at the Librarian: `refused`, nothing stored.
- The eval allows no fallback: an eval-plan turn (`fallback=None`) that fails stays failed (pins appendix J).
- Gemini unchanged: the golden turn, `test_chat_stream.py`'s error frame byte for byte, a Gemini exception still
  raised raw.
- The canary sweep of 3.7 for every failing path.

**Must not change:** the Gemini path's events, errors and logs; the eval's call-ceiling detection by class name
(`evals/runner.py:478`); the reader-facing error sentence.

**Reviewer attacks:** could a tool have written before `tools_ran` became True (`find_books`'s steps are told
through `state.tell`, `turn.py:113-115`; a Librarian tool event is read before the tool runs; is there any write
before the first model call, such as the app note or a brief); a fallback after a cancellation; the turn deadline
against the 60 s call deadline, the 45 s Explorer share, the one retry and Cloud Run's 300 s (rule 8's arithmetic);
a `ChatBackendError` built inside an `except` (chained context); the refusal flag set by a sub-agent but read as
the Librarian's; the ContextVars of the failed Claude open still set when Gemini opens.

**Owner action in production:** none.

**As built (31 Dec, ADR-145), where it differs from the above:**
- The registry names `ClaudeWebChatBackend`, a subclass of the eval's `ClaudeChatBackend` that carries the limits and
  the `unavailable` wrapping; the eval's backend is unchanged.
- The notice event is `{"answered_by": "standard_model"}`. The error event's `kind` is added only for a
  `ChatBackendError` on a turn that did not start on Gemini; a raw exception (a failure of the Gemini fallback itself)
  keeps today's frame.
- Item 12 for Claude runs `test/data/evals/claude_trace_probe.py` in a process of its own (the eval's Claude route),
  with a search of the record and the trace store for the key.
- Item 1 on Claude found the Claude Explorer declaring its own docstring instead of the registry's description; mended
  in `claude_explorer.py` (bugs.md, 31 Dec).
- A refusal ends as `refused` only when it was the Librarian's and left `(no response)`.

### S3. Deploy wiring, opt-in (workflow only)

**Ships:** `deploy.yml:249-250`: `${{ vars.CLAUDE_WEB_SECRETS == 'enabled' &&
',CLAUDE_CHAT_API_KEY=librarian-claude-chat-key:latest,CLAUDE_WEB_ALLOWED_USERS=librarian-claude-web-allow:latest' ||
'' }}` appended to `--set-secrets`, and `CLAUDE_WEB_PRESET` appended to `--set-env-vars` only under the same
condition, with a comment block in the style of `:176-181`. `evals/config.py`'s stray-setting list learns
`CLAUDE_WEB_ALLOWED_USERS` and `CLAUDE_WEB_PRESET` (an eval process must not carry them). The runbook for section 7
goes into `docs/project_notes/key_facts.md`.

**Tests:** a unit test that renders the two flag lines with the Variable unset and checks them byte-equal to today's;
the eval stray-setting test.

**Must not change:** the deploy's flags with the Variable unset.

**Reviewer attacks:** `--set-secrets` replaces the whole set, so a typo in the condition drops existing secrets; a
value that reaches a public log; the expression's behaviour when the Variable is set but a secret is missing (the
deploy fails and rolls back: say so in the runbook).

**Owner action in production:** none to merge. S3 stays its own PR: a workflow file is reviewed by itself.

### S4. Who answered: message columns, storage, and the data for the label (backend + migration)

**Ships**
- Migration (parent `d7e8f9a0b1c2`): four nullable `TEXT` columns on `messages`: `provider`, `model`, `key_source`,
  `fallback_reason`; no default, index or constraint; `lock_timeout` 5 s. NULL reads as "Gemini on the app's key, no
  fallback".
- `db/models.py`: the four mapped `deferred` with `server_default=FetchedValue()` and eager defaults off, as
  `d7e8f9a0b1c2` did for `usage` (ADR-139 step 6), so a Gemini message's INSERT and an entity load name none of
  them.
- `chat/transcript.py::append_message(..., answered_by=None)`: sets the columns only when given. `run_turn` gives
  them on the assistant message only when the plan's route is not Gemini's, the turn fell back, or the plan has
  `unavailable`.
- `messages_with_recommendations`: an `answered_by` object only on messages that have one (a column-explicit read);
  other messages' JSON is unchanged.
- `chat/stream.py`: an `answered_by` SSE event after `text` on such turns only.

**Files:** `alembic/versions/<new>_messages_answered_by.py`, `db/models.py`, `chat/transcript.py`, `chat/turn.py`,
`chat/stream.py`; tests in `test/unit/` and `test/integration/`.

**Tests**
- Unit: the INSERT of a Gemini message compiled with `postgresql.dialect()` names none of the four; a Claude one
  names them.
- `db_integration` (CI only): upgrade and downgrade; **the pre-state schema test (rule 11):** the four columns
  dropped, then `plan_turn`, a Gemini `run_turn` and `GET /api/conversations/current` succeed; the previous image's
  INSERT works after the migration; a Claude turn stores and reads back `answered_by`; the budgets test of 3.6.
- The empty-list pin of S1 extended: a Gemini reader's `/api/conversations/current` JSON byte-equal before and after.

**Must not change:** any Gemini reader's stored rows (the four stay NULL) or responses.

**Reviewer attacks:** any query that entity-loads `Message` before the migration (the eval's template databases
included, and `transcript` history reads in `plan_turn`); `deferred` without `FetchedValue` rendering NULLs (the CI
catch of #427); the down migration losing anything but the four columns.

**Owner action in production:** yes, in the house order, on his word: back up, migrate, read back (read-only),
merge, deploy (section 7, O5). The startup guard refuses this slice's image until the migration has run.

**As built (31 Dec, ADR-146), where it differs from the above:** the migration is `e8f9a0b1c2d3` (parent
`d7e8f9a0b1c2`); `answered_by` is `{"provider", "model", "key_source", "fallback_reason"}`, absent on a plain turn; a
listed account's not-set-up turn stores the routing reason (`no_key`, `settings`, `warm_failed`); the read of who
answered runs only while the allow-list is in use, so with it empty a conversation loads with the statements it always
did; the pre-migration test runs the transcript, the thread note and items, the server's history select and the daily
count on the dropped columns.

### S5. What the owner sees: the label, the fallback notice, the typed errors (frontend, visual)

**Ships**
- `ReplyModelLabel` lifted from PR #275 with its `.reply-label` styles only, extended by variants: Claude on
  Shelfwright's key ("Claude Haiku 5.5"), a fallback ("Standard model: Claude was not available for this reply"),
  and not set up ("Standard model: Claude is not set up"). No Settings link (Settings is #192's). Final wording is
  shown in the screenshots.
- `api/client.ts`: parse `notice`, `answered_by` and the `error` event's `kind`; `ChatMessage` gains `answeredBy`.
- `views/ChatView.tsx` (`:242-251`): the label under the bubble when `answeredBy` is present; a sentence per error
  kind for the owner's Claude turns (`rate_limited`, `provider_busy`, `provider_error`, `call_ceiling`, `refused`,
  and the key kinds part-way), else today's `GENERIC_CHAT_ERROR` (`client.ts:522`).

**Tests:** vitest for each variant and kind; a message without `answeredBy` renders exactly as today; an unknown kind
renders the generic sentence. The QC harness (`frontend/qc*.tsx`, memory "QC harness") with scenarios for each state.

**Must not change:** the view of any message without `answeredBy` (every other reader's).

**Reviewer attacks:** a label shown on a message with no `answered_by`; a provider message reaching the screen; the
label's colour contrast in dark mode; layout on a narrow phone.

**Owner action:** screenshots, desktop and mobile, light and dark, of the label, the fallback and each error, before
merge (his frontend rule; standing merge approval does not waive it).

### S6. Enablement (no code; the owner's word)

The steps of section 7, after S1 to S5 are merged and deployed. Then the owner chats. After his first turns, a
read-only check (pre-approved): his usage rows today by `vendor`, `key_source`, `model`, counts and token sums only;
the service's logs for the key's first characters (a count, expected 0); the console's cost against the rows.

---

## 5. Failures: what happens and what the reader sees

Kinds are `claude_client.error_kind`'s (`:144-169`), corrected for the ADK route: no stream (so no in-stream error),
the SDK's retries off and one retry of ours (ADR-139). "Before" means no tool had been called (`tools_ran` False).
Only the allow-listed owner can reach any row of this table; every other reader is on Gemini as today.

| What happened | Signal | Kind | Our retry | Before any tool | After a tool |
|---|---|---|---|---|---|
| Key invalid, revoked, expired | 401 | `key_invalid` | no | Gemini answers; notice; label "Standard model: Claude was not available" | the turn stops; error with kind; nothing stored |
| Key may not do this | 403 | `key_no_permission` | no | same | same |
| No credit | 402, `billing_error`, `linked_organization_billing_unavailable`, or a 400 opening "Your credit balance is too low" | `no_credit` | no | same | same |
| Spend limit (workspace, contract, linked org, tier's monthly cap) | the three `*_spend_limit_reached` codes (the tier's cap is a 429 with that code), or a 400 opening "You have reached your specified API usage limits" | `spend_limit` | no | same | same |
| Rate or ramp limit | 429 | `rate_limited` | once, 0.5 s, never the server's `retry-after` | Gemini answers; notice | stops; error with kind |
| Anthropic overloaded | 503, 529 | `provider_busy` | once | stops; error with kind (appendix C: no fallback) | same |
| Other API error, no answer, the 60 s call deadline | other status; connection broken (`unreachable`); `deadline`; `internal` | `provider_error` | once where allowed (408, 409, 5xx, broken connection; not on `x-should-retry: false`) | stops; error with kind | same |
| Client refused to build, or `open` refused its settings | `ValueError` before any request | `unavailable` (new) | no | Gemini answers; notice | not reachable (nothing ran) |
| Allow-listed, but no key, bad settings or failed warm-up | at plan time | (none) | no | Gemini answers; label "Claude is not set up"; one WARNING naming the reason | not reachable |
| Safety refusal by an ADK agent | `refusal` stop → `FinishReason.SAFETY`, empty response | `refused` | no | stops; a short sentence saying the request was declined (no fallback: not a key failure) | same |
| 30 model calls in one ADK invocation | `LlmCallsLimitExceededError` | `call_ceiling` | no | stops; error with kind | same |
| The whole turn passes 240 s | our `asyncio.timeout` | `call_ceiling` | no | stops; error with kind | same |
| Any failure inside the Explorer tool or the search's helpers (any kind; web search off in the organization; a failed search; a paused search past its limit) | the helper's `problem` | (none) | the helper's one retry | not reachable (a tool is running) | the tool returns its problem; the turn goes on |
| The reader leaves, or Cloud Run's deadline closes the connection | cancellation | (none) | no | clients closed; nothing stored; no fallback | same |

Until S5, "error with kind" shows today's sentence and "notice" shows nothing; that is why the list stays empty until
S5 is merged.

**31 Dec 2026, ADR-148:** the "Before any tool" column above no longer falls back. Every row that said "Gemini
answers" now stops with its kind and the offer of the standard model, and so do `provider_busy`, `provider_error`
and a `call_ceiling` from the turn's deadline before any tool; `refused` stops with no offer; "Allow-listed, but no
key, bad settings or failed warm-up" (and a routing fault after the account is found on the list) stops as
`unavailable` with the offer. ADR-148 has the full table.

---

## 6. Questions for the owner

Two. Everything else in this plan is settled from the spec, the records or the code (section 2).

1. **Which key pays.** Recommended: a new key in its own Anthropic workspace (for example `shelfwright-web`) with a
   monthly spend limit of $10, not the eval's key. The console then shows the web chat's cost alone, the spend limit
   is the hard stop (the spec: *"Only Anthropic's own spend limit is a hard stop"*), and a leak or revocation of one
   key does not stop the other. At the smoke runs' prices (Haiku 5.5, about $0.004 to $0.01 a turn) $10 is about a
   thousand turns.
   Reply: `190 web: new key in its own workspace, limit $10`
2. **Which preset his own turns start on.** The owner's three presets (decision 4) are built; unset is Economy (Haiku
   5.5 for all four), the only one that has run on this route (both smoke runs). The design's default, Balanced
   (Sonnet 5.5 for the Librarian and the Critic), is "confirmed or changed by the comparison", and neither Balanced nor
   Best has run on this route: Sonnet 5.5 and Opus 5.5 think on every call, and the new cycle's Critic step has 7
   seconds. Recommended: start on Economy, and move to Balanced after the comparison, by the repo Variable
   `CLAUDE_WEB_PRESET` and a redeploy, no code change.
   Reply: `190 web: start on Economy`

---

## 7. Production steps for the owner (none is done by the builder)

In order, each on his word, after S1 to S5 are merged (O5 belongs to S4's merge):

- **O1. Anthropic Console:** create the workspace and the key of question 1; set the workspace's spend limit.
- **O2. The key into Secret Manager**, pasted by him, never through an assistant:
  `gcloud secrets create librarian-claude-chat-key --replication-policy=automatic --data-file=-`
  then paste the key, Enter, Ctrl-D (Ctrl-Z, Enter in a Windows terminal).
- **O3. The allow-list into Secret Manager, never printed.** Written exactly `id` or `id1,id2`: a trailing newline or
  CRLF and spaces around the whole or an entry are stripped; a trailing, leading or doubled comma, `;`, a newline or a
  space as separator, quotes, a JSON list, a BOM or a zero-width character void the WHOLE list (one warning; every
  turn, his included, is Gemini with no reason shown).
  Through the Cloud SQL proxy, a read-only query of his
  own account id piped straight in:
  `psql "$DATABASE_URL" -tA -c "select id from users where email = lower('<his sign-in email>')" | tr -d '\n' |
  gcloud secrets create librarian-claude-web-allow --replication-policy=automatic --data-file=-`
  (with `DATABASE_URL` piped inline from Secret Manager as the project's prod recipe does). The email appears only
  in his own command line, not in any setting.
- **O4. Access for the runtime service account**, for each of the two secrets:
  `gcloud secrets add-iam-policy-binding <secret> --member=serviceAccount:librarian-api-runtime@<project>.iam.gserviceaccount.com --role=roles/secretmanager.secretAccessor`
- **O5. (S4) The migration:** back up (`gcloud sql backups create ... --description="pre messages answered_by
  migration (#190)"`), migrate one revision, read back the four columns and the row count (read-only), merge S4,
  deploy.
- **O6. Turn it on:** set the repo Variable `CLAUDE_WEB_SECRETS=enabled` (and `CLAUDE_WEB_PRESET` to `balanced` or
  `best` if question 2's answer is not Economy), then re-run the deploy workflow. If a secret is missing or unreadable
  the deploy fails and the old revision keeps serving. Never set `ANTHROPIC_LOG`. With the list in use every instance
  loads the Anthropic SDK and ADK's Anthropic module at start-up: watch instance memory after the deploy (production
  has had out-of-memory kills).
- **O7. Turn it off:** delete the Variable `CLAUDE_WEB_SECRETS` and redeploy (the secrets are no longer mounted;
  every turn on Gemini). Quicker for a key problem: add an empty version to `librarian-claude-web-allow`
  (`printf '' | gcloud secrets versions add librarian-claude-web-allow --data-file=-`) and redeploy. Revoking the key
  in the console stops spending at once; his turns then fall back with a notice (section 5).

A change to the list or the key takes effect at the next instance start (env secrets are resolved then), so each
change is followed by a redeploy.

---

## 8. What in the spec the code has overtaken

1. **The loop.** The spec's own Claude loop on the Messages API (approach 2, appendices D and I) was replaced by
   ADK's `AnthropicLlm` on a guarded client (owner, 29 Dec; ADR-139). Streaming events, the loop's stop-reason
   handling and its retry rules are ADK's and ours as ADR-139 records, not appendix D's.
2. **The Explorer** is a helper call over the Messages API with Claude's web search, offered as a function tool
   (`claude_explorer.py`), not a sub-agent; it allows 3 searches a call, the ideas' web requests 2 (ADR-141); the
   spec said 2 per Explorer call.
3. **Model settings.** The route reads the agents' shared settings (`LIBRARIAN_MODEL` ...), which production sets to
   Gemini ids. The web route must carry its own models (S1). The spec's presets (Balanced with Sonnet 5.5) are
   #192's; the code's default is Haiku 5.5 for every agent, and Fable is refused (`ACCEPTED_MODELS`).
4. **Thinking.** The spec says thinking cannot be switched off on Sonnet 5.5 and Opus 5.5; the code sends `disabled`
   where accepted, sends nothing to the rest, and refuses any agent that asks for the text (ADR-139 step 5).
5. **Usage columns.** The spec's `cache_write_input_tokens` and `search_requests` are `cache_creation_input_tokens`
   and `web_search_requests` in the code (`d7e8f9a0b1c2`, already in production); its `turn_id` was not added and
   moves to #192.
6. **Retries.** The spec retries a rate limit "once, if the wait is short"; the code never honours `retry-after` and
   retries once after 0.5 s of its own.
7. **Routing in `plan_turn`.** The spec has `plan_turn(user_id)` build the route from the database; here the endpoint
   resolves it (`web_route`) and passes it in, so the eval's `plan_turn(user_id)` stays byte-identical.
8. **The conformance suite on both backends** is in the spec; only the Gemini harness exists. S2 builds the Claude
   one.
9. **The error kinds** need one more, `unavailable`, for a route that could not start without sending anything.
10. **The design's token ceilings** (400,000 input, 40,000 output per turn) are not built here; the call ceiling, the
    per-call output floor and the turn deadline are (section 2).

---

## 9. Residual risks and what is not verified

- **Nothing in this plan was run.** Every claim about the code is from reading it at `a8851363`.
- **The real API's failure responses** (401, 402, the credit and spend-limit 400s, 429, 529) are known from the
  documentation and the SDK's source, and exercised only on the fake transport. The credit and spend-limit 400s are
  matched by their opening words; a changed wording falls to `provider_error` (a stop, never a wrong fallback).
- **Cloud Run's request deadline** closing an SSE stream and Starlette cancelling the generator is inferred, not
  tested on Cloud Run; the 240 s turn deadline is there so a Claude turn ends first.
- **A helper request in flight at cancel or timeout** runs on in its thread on Linux until its read timeout (up to
  45 s), billed, with no usage row (ADR-139 step 4). The meter reads low in that case.
- **A retry after a 5xx or a dropped connection** can be billed twice (ADR-139).
- **A cancellation's traceback frames** hold the SDK's httpx request, whose headers hold the key (their `repr` hides
  them). `sse_turn` suppresses the `CancelledError` and nothing logs its frames today; an error reporter that renders
  frame locals must never be turned on (operator rule, ADR-139).
- **Operator rules, not checks:** production never runs at DEBUG, never sets `ANTHROPIC_LOG` (the client refuses
  anyway) or `SSLKEYLOGFILE`.
- **Behaviour on Haiku 5.5.** The second smoke run presented no book in two of three opening turns, on the old
  cycle. The owner's turns are a trial of the route, not a measurement; the comparison measures quality.
- **A Claude turn still spends Shelfwright's Gemini money** (embeddings, look-up scouts), counted as today.
- **What goes to Anthropic** on the owner's turns: the prompts, his messages, up to 30 earlier messages, the app note
  and tool results (his own history and list), under his own agreement with Anthropic. Anthropic's retention was not
  looked up (spec, appendix G).
- **The allow-list is read per turn but resolved per instance start**: a removed id keeps Claude on instances
  started before the change until the redeploy.
- **The `refused` detection** rests on ADK 2.17.1's mapping of `refusal` to `SAFETY` (read in its source); an ADK
  upgrade is guarded by the S2 test.
