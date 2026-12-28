# Chat Backend Interface (stage 1 of the Claude backend, #189) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Put the web chat's and the eval's turn behind a provider-neutral interface (protocol, request with route, backend registry, tool registry, error type, conformance suite), with ADK registered as the `gemini` backend and nothing a reader or the eval sees changing.

**Architecture:** A new module `chat/backend.py` holds the contract: `TurnRequest` (with its `Route`), the `ChatBackend` and `ChatConversation` protocols, `ChatBackendError`, and a registry that maps a provider name to a backend class, imported lazily so `chat/` and the eval never load ADK at import time. `agents/gemini_chat.py` is the Gemini adapter: today's `runtime.build_runner` plus `runtime.astart_conversation`, unchanged, behind `ChatBackend.open(request)`. `run_turn` builds one `TurnRequest` from the plan and hands it to its `open_conversation` argument, so any backend's `open` is a valid opener. A second list of each agent's tools, `agents/tool_registry.py`, sits beside `agents/services.py` (which does not change), kept in step by a tool-by-tool test. Golden tests written first, on main, pin what ADK declares, sends, streams, stores and meters; they must pass unchanged after every task.

**Tech Stack:** Python 3.11, google-adk 2.14.1, google-genai, FastAPI (SSE), pytest, ruff, uv. No new dependency.

**Spec:** `docs/superpowers/specs/2026-12-16-own-claude-key-design.md`, stage 1 ("The interface, with no behaviour change"), approach 1 (option b), appendices H, J and K. Issue #189.

## Questions for the owner

Each changes what gets built. The plan is written with the recommended answer.

1. **The opener receives one request object.** Today `run_turn` calls
   `open_conversation(user_id=..., session_id=..., history=..., on_event=...)`. The plan changes
   it to `open_conversation(request)`, where `request` is a `TurnRequest` carrying the route.
   Then `ChatBackend.open` is itself an opener, the eval's `open_eval_conversation` becomes
   `open_eval_conversation(request)`, and stage 4's fallback can reopen with "the same request"
   as appendix J says. Cost: about fifteen fake openers in tests change shape, seven of them
   in `test/integration/` (CI-only, `db_integration`). The alternative keeps the four keywords
   and builds the request inside the web opener; no fake changes, but the request is then
   built in two places (web and eval) and `run_turn` never sees it.
   **Recommended: one request object (as planned).**
2. **The eval configuration's backend name stays `"adk"` in stage 1.** The new registry names
   the ADK backend `gemini` (design, binding). `evals/config.py` accepts only
   `backend = "adk"`, and the run records it as `config.backend`. Renaming it now would change
   what a baseline run records. **Recommended: leave `"adk"` until stage 2, which adds
   `"claude"` there and maps the config name to a registry name.** If you want the rename
   now, it becomes a step in Task 4.

## Global Constraints

- **Stage gates.** Eval part 1 is merged (#253, `b3aa98f`), so that gate is met. The design's
  stage 0 gate holds: nothing that changes product code (PR B below) merges before the Gemini
  baseline run is recorded. PR A (Task 1) adds tests only; whether it may merge earlier is the
  owner's call at merge time.
- **Two PRs.** PR A = Task 1, merged first, so CI proves the golden tests against main itself.
  PR B = Tasks 2 to 6. Task 5 may go in its own PR if it is built in parallel.
- **No behaviour change.** Stage 1's "Must not change" list (Acceptance criteria below) binds
  every task. "No behaviour change" means appendix J's sense: ADK raises what it raises today,
  `sse_turn` logs what it logs today, the eval's class-name ceiling detection
  (`LlmCallsLimitExceededError`) keeps working. **Nothing wraps ADK.**
- **Files that do not change in this stage** (checked at the end of every task of PR B, from
  the worktree root):
  ```bash
  git diff --exit-code $(git merge-base HEAD origin/main) -- \
    src/agentic_librarian/agents/services.py src/agentic_librarian/agents/metering.py \
    src/agentic_librarian/agents/runtime.py src/agentic_librarian/agents/prompts.py \
    src/agentic_librarian/agents/prompt_files src/agentic_librarian/agents/backends \
    src/agentic_librarian/agents/pipeline.py src/agentic_librarian/chat/stream.py \
    src/agentic_librarian/chat/thread_note.py src/agentic_librarian/core \
    src/agentic_librarian/evals/suite.py src/agentic_librarian/evals/records.py \
    src/agentic_librarian/evals/config.py src/agentic_librarian/mcp frontend \
    pyproject.toml uv.lock \
    test/unit/adk_scripted.py test/unit/test_gemini_turn_golden.py \
    test/unit/test_adk_mesh_declarations.py test/data/chat
  ```
  Expected: no output, exit 0. The last four paths are Task 1's golden tests: after Task 1
  they are never edited. If one fails, the refactor changed behaviour; fix the refactor, not
  the test.
- **`AGENT_BACKEND` and the command-line Claude backend (`agents/backends/`) are untouched.**
  The new names must not reuse `get_backend`, `BackendConversation` or
  `RecommendationBackend`.
- **No model call, no paid call, no network.** Every test drives scripted models. Fixtures set
  `GOOGLE_API_KEY` to a dummy value. The optional baseline re-run (up to $6) is not part of
  this plan; it runs only if the owner asks.
- **No new dependency.** `pyproject.toml` and `uv.lock` do not change. `anthropic` comes in
  stage 2, `google-cloud-kms` in stage 5.
- **Environment:** `uv sync --locked --extra dev --extra claude` in the worktree; tests with
  `.venv/Scripts/python -m pytest ...` from the worktree root. Never `pip install`.
- **Before every commit:** `uvx ruff check <files>` and `uvx ruff format <files>`, then the full
  unit suite `.venv/Scripts/python -m pytest test/unit -q` (green by default, ADR-063: any
  failure is real). On a low-memory host CI is the full-suite gate (owner's standing rule).
- **No `[skip ci]`** anywhere in a commit message or PR.
- **Warnings are errors.** Do not add or loosen a `filterwarnings` entry.
- **Database:** nothing in this stage needs one. App models are Postgres-only: never run them
  on sqlite. Usage rows are captured by swapping `core.usage.db_manager`; the transcript by
  monkeypatching `transcript.append_message` and `transcript.turn_recommendations`. The
  `test/integration/` files Task 4 edits are `db_integration` and run only in CI: the PR's
  first CI run is the merge gate for them.
- **Test data:** invented titles, authors and texts only. No reader data.
- **Comments explain why.** Google-style docstrings and type hints on every new public
  function and class.
- **No screenshot:** nothing a reader sees changes.
- **Design names are illustrative; the names below are this plan's choice** (marked "(choice)"
  where they first appear). Later tasks must use them exactly.

## Review Focus

Inputs the spec implies that no acceptance item names, most likely to bite first. Each has a
test in the task named.

1. **Two readers' turns at once on one instance.** Each turn's tools and usage rows must
   carry its own reader, conversation and turn, with the request and backend holding no
   shared state. Test: `test_two_turns_at_once_keep_their_own_context_and_rows` (Task 6).
2. **A turn into a continued or moved conversation (#264).** The request must carry that
   conversation's id and history, not the reader's newest. Test:
   `test_run_turn_opens_the_plans_own_conversation_when_it_was_moved_or_continued` (Task 4).
3. **A route naming a provider nobody registered** (a typo in stage 4). The turn must fail
   before any model call, store nothing, and end the stream with today's generic error.
   Tests: `test_an_unknown_provider_is_refused_by_name` (Task 3) and
   `test_a_route_to_an_unknown_provider_ends_the_stream_with_the_generic_error` (Task 4).
4. **The eval started in a fresh process.** Importing `evals.runner` must still load neither
   ADK nor `agentic_librarian.agents`, now that it refers to `chat.backend`. Tests: the existing
   `test_importing_runner_suite_and_config_loads_no_adk` and
   `test_importing_the_interface_loads_no_adk_and_no_agents` (Task 2).
5. **A first turn with no history.** The request must carry `[]`, and ADK must seed nothing.
   Test: `test_a_first_turn_sends_an_empty_history` (Task 4), with the existing
   `test_no_history_seeds_no_events`.

## Acceptance criteria (the design's stage 1, verbatim) and where each is met

**Ships:** "the protocol, the request object with its route, a registry of backends, the tool
registry as a second list, the error type for later backends, the conformance suite, and ADK
registered as the `gemini` backend. Nothing wraps ADK: it raises what it raises today."

| Item | Task |
|---|---|
| the protocol | 2 (`ChatBackend`, `ChatConversation`) |
| the request object with its route | 2 (`TurnRequest`, `Route`), wired in 4 |
| a registry of backends | 3 (`get_chat_backend`) |
| the tool registry as a second list | 5 (`agents/tool_registry.py`) |
| the error type for later backends | 2 (`ChatBackendError`) |
| the conformance suite | 6 |
| ADK registered as the `gemini` backend | 3 (`GeminiChatBackend`), used by web and eval in 4 |
| nothing wraps ADK | 1 (golden error tests), 3 (adapter test), 6 (item 9) |

**Proven safe by:** "the existing prompt hashes (ADR-096); a snapshot of every tool declaration
ADK builds, captured from main before the change and compared after; a scripted fake model
driven through the real ADK runner before and after (same events, usage rows and stored
messages); the conformance suite on the ADK backend; optionally the baseline run again (up to
$6)."

| Item | Where |
|---|---|
| existing prompt hashes | `test/unit/test_chat_prompt_files.py` (unchanged) plus each agent's current rendered instruction digest in Task 1's snapshot (the existing digests pin version 1 only; see "Where main differs") |
| declaration snapshot | Task 1: `test_adk_mesh_declarations.py` + `test/data/chat/adk_mesh_declarations.json` |
| scripted model before and after | Task 1: `test_gemini_turn_golden.py`, unchanged through Tasks 2 to 6 |
| conformance suite on ADK | Task 6 |
| baseline re-run | not planned; the owner's option |

**Must not change:** "any prompt text, `agents/services.py`, `agents/metering.py`, the body of
`LibrarianConversation.asend`, ADK's exceptions, what `sse_turn` logs, the eval's ceiling
detection, the SSE events, anything the reader sees."

| Item | Pinned by |
|---|---|
| any prompt text | prompt digests (ADR-096) + snapshot's `instruction_sha256` + golden `LIBRARIAN_SYSTEM_SHA256`; `prompts.py` and `prompt_files/` in the no-change list |
| `agents/services.py` | no-change list; declaration snapshot |
| `agents/metering.py` | no-change list; golden usage rows; `test_subagent_usage_metering.py` |
| body of `LibrarianConversation.asend` | `runtime.py` is in the no-change list (whole file) |
| ADK's exceptions | golden `test_a_failing_model_call_reaches_the_caller_unwrapped...` and `test_the_call_ceiling_raises_adks_own_error...`; Task 3 adapter test |
| what `sse_turn` logs | golden failing-call test asserts the log record; `chat/stream.py` in the no-change list |
| the eval's ceiling detection | golden ceiling test calls `evals.runner._error_kind`; existing `test_a_turn_that_hits_the_model_call_ceiling_is_recorded_as_such` |
| the SSE events | golden SSE frame list |
| anything the reader sees | golden SSE frames (reply, recommendations, error text); `frontend` in the no-change list |

## How the new interface relates to `agents/backends/`

`agents/backends/` (ADR-045) is the older, synchronous abstraction selected by `AGENT_BACKEND`:
`RecommendationBackend.run_recommendation` for the one-shot pipeline and the CLI, and
`BackendConversation.send` for the command-line chat. `adk` wraps the pipeline; `claude` runs
the Claude Agent SDK on the owner's subscription. It is not on the web chat's or the eval's
path and stays as it is.

The new interface serves only the turn seam the web chat and the eval share
(`chat.turn.run_turn`). It is async (`asend`), takes a request with a route, and its
`gemini` backend reuses `runtime.astart_conversation`, the same function
`ADKBackend.start_conversation` reaches. The two share no names. One overlap to be aware of:
from stage 2 the word `claude` names two things, `AGENT_BACKEND=claude` (the command-line Agent
SDK backend) and the chat provider `claude` (the Messages API). The ADR written in Task 6
says so. Retiring the old abstraction is the owner's later decision (design, non-goals).

## Where main differs from the design

The design was checked against `07345a7`. On main (`b3aa98f`):

1. **Dormant conversations (#273, ADR-097).** `plan_turn(user_id, *, continue_conversation=None)`
   now chooses between the active conversation and a named one, and `TurnContext` carries
   `started_new` and `moved`. `sse_turn` opens every stream with a `conversation` event and
   takes `prior_messages`. The route is added beside these without touching them; Review
   Focus 2 covers a moved or continued turn.
2. **History seeding (#274).** Seeded replies now carry the runner's root agent name, so ADK
   shows the Librarian its earlier replies as its own `model` turns. Appendix K's row
   "user-role blocks ... (bug #271)" is out of date. The golden test pins the fixed behaviour.
3. **The eval is on main** (`evals/runner.py`, `evals/suite.py`), not on a branch. Its opener is
   `open_eval_conversation(*, user_id, session_id, history, on_event)`; `suite.py` calls
   `run_case` without an opener, so it does not change. `EvalConfig.backend` is
   `Literal["adk"]` (Question 2).
4. **The prompt digests pin version 1.** `test_chat_prompt_files.py` checks
   `render_*(..., version=1)` against digests from `183e103`; the Librarian is now at version 2
   (`#277`). Today's rendered text is pinned only through the manifest's file digests. Task 1's
   snapshot adds a digest of each agent's current rendered instruction.
5. **`core.usage.record_llm_call` has no `key_source` argument;** it writes `"app"`. The design's
   rule "whose key paid passed as an argument" applies to stage 2 onward; stage 1 does not
   touch `core/usage.py`.
6. **`LibrarianConversation.close`'s docstring** cites `BackendConversation` (the old protocol).
   It is left as is, because `runtime.py` must not change; the ADR notes it.

## File structure

| File | Task | Responsibility |
|---|---|---|
| `test/unit/adk_scripted.py` (create) | 1 | Scripted Gemini model, usage capture, tool recorders, transcript capture for real-runner tests |
| `test/unit/test_adk_mesh_declarations.py` (create) | 1 | Declaration snapshot test and its capture function |
| `test/data/chat/adk_mesh_declarations.json` (create) | 1 | The snapshot, captured on main |
| `test/unit/test_gemini_turn_golden.py` (create) | 1 | Scripted turns through the real runner: frames, rows, stored messages, errors |
| `src/agentic_librarian/chat/backend.py` (create) | 2, 3 | Route, TurnRequest, protocols, error type, backend registry, `open_backend` |
| `test/unit/test_chat_backend.py` (create) | 2, 3 | Unit tests of the above |
| `src/agentic_librarian/agents/gemini_chat.py` (create) | 3 | `GeminiChatBackend` |
| `test/unit/test_gemini_chat_backend.py` (create) | 3 | Adapter tests on a fake runner |
| `src/agentic_librarian/chat/turn.py` (modify) | 4 | `TurnPlan.route`; `run_turn` builds the request |
| `src/agentic_librarian/api/main.py` (modify, lines 16 and 484-486) | 4 | Web opener through the registry |
| `src/agentic_librarian/evals/runner.py` (modify, lines 54 and 89-102) | 4 | Eval opener takes a request |
| test fakes (modify) | 4 | `test_chat_turn.py`, `test_chat_stream.py`, `test_evals_runner.py`, `test/integration/test_chat_api.py`, `test/integration/test_evals_runner_db.py` |
| `src/agentic_librarian/agents/tool_registry.py` (create) | 5 | The second list of each agent's tools; neutral declarations |
| `test/unit/adk_tools.py` (create) | 5 | ADK declaration to neutral form, for comparison only |
| `test/unit/test_tool_registry.py` (create) | 5 | Tool-by-tool comparison with ADK |
| `test/unit/chat_conformance.py` (create) | 6 | Backend-neutral harness protocol, script steps, turn driver |
| `test/unit/conformance_gemini.py` (create) | 6 | The Gemini harness |
| `test/unit/test_chat_backend_conformance.py` (create) | 6 | Appendix H items, parametrized over harnesses |
| `docs/project_notes/decisions.md`, `key_facts.md` (modify) | 6 | ADR for stage 1; where the interface lives |

## Order and parallel work

```
Task 1 (PR A, merge first)
  -> Task 2 -> Task 3 -> Task 4 -> Task 6     (PR B)
  -> Task 5 --------------------------^
```

Task 5 can run beside Tasks 2 to 4: it touches only its own new files. Everything else is
sequential. Main is releasable after every task: Tasks 2, 3 and 5 add code nothing calls yet;
Task 4 switches the web chat and the eval to the new path with the golden tests as proof;
Task 6 adds tests and docs.

---

### Task 1: Golden tests of today's behaviour, on main

Characterization tests: written against main and expected to **pass** on main. They are the
"before" half of every proof in this plan and are never edited afterwards.

**Files:**
- Create: `test/unit/adk_scripted.py`
- Create: `test/unit/test_adk_mesh_declarations.py`
- Create: `test/data/chat/adk_mesh_declarations.json`
- Create: `test/unit/test_gemini_turn_golden.py`

**Interfaces:**
- Consumes: main as it is. `api.main._open_conversation`, `evals.runner.open_eval_conversation`,
  `chat.turn.run_turn`, `chat.stream.sse_turn`, `agents.services.create_agent_mesh`.
- Produces (in `test/unit/adk_scripted.py`, reused by Task 6):
  - `class ScriptedGemini(Gemini)`: answers each model call from `SCRIPTS[agent]` (agent read
    from `llm_request.config.labels["adk_agent_name"]`, as in
    `test_subagent_usage_metering.py`) and appends `Received(agent: str, system_instruction: str,
    contents: list[tuple[str, list[str]]])` to `RECEIVED`. A script entry may be an
    `LlmResponse`, an `Exception` instance (raised), or the `BLOCK` sentinel (awaits an
    `asyncio.Event` that is never set).
  - `scripted(monkeypatch) -> dict[str, list]` (a plain function the test fixtures call): sets
    `GOOGLE_API_KEY=test-adk-key`, patches `services._gemini` to build `ScriptedGemini`, clears
    `SCRIPTS` and `RECEIVED`, and returns `SCRIPTS`.
  - `text(text: str, usage, model_version: str) -> LlmResponse`,
    `calls(pairs: list[tuple[str, dict]], usage, model_version: str) -> LlmResponse` (one
    response, one `function_call` part per pair, in order), `usage(prompt: int, candidates: int,
    thoughts: int = 0, tool_use: int = 0)`.
  - `capture_usage(monkeypatch) -> list` (swaps `core.usage.db_manager`, returns the row list),
    `row_tuples(rows) -> list[tuple]` (sorted `(vendor, model, input_tokens, output_tokens,
    user_id, conversation_id, key_source)`).
  - `record_tool(monkeypatch, name: str, returns: object) -> list[ToolSeen]`: replaces
    `services.<name>` with a recorder wrapped by `functools.wraps(original)` (so ADK reads the
    same signature) that appends `ToolSeen(user_id, conversation_id, turn_id, off_loop: bool)`
    and returns `returns`. `off_loop` is True when no event loop is running in the calling
    thread.
  - `capture_transcript(monkeypatch, items: list[dict]) -> list[tuple]`: patches
    `transcript.append_message` (records `(conversation_id, role, content, turn_id)`) and
    `transcript.turn_recommendations` (returns `items`).
  - `Received` and `ToolSeen` are frozen dataclasses with the fields above;
    `Received.system_instruction` is the request's `config.system_instruction` as text.
  - Constants `CHAT_MODEL = "gemini-3.1-flash-lite"`, `GROUNDING_MODEL = "gemini-3.5-flash-lite"`.

- [ ] **Step 1: Write the scripted-model helper** `test/unit/adk_scripted.py` with the interface
  above. Copy the pattern from `test/unit/test_subagent_usage_metering.py`; do not edit that
  file.

- [ ] **Step 2: Write the declaration snapshot test** in `test/unit/test_adk_mesh_declarations.py`.

  A fixture `mesh_env(monkeypatch)` deletes every environment variable whose name starts with
  `ADK_` or `GOOGLE_GENAI_`, and `LIBRARIAN_MODEL`, `ANALYST_MODEL`, `CRITIC_MODEL`,
  `GEMINI_MODEL`, `GROUNDING_MODEL`, `EXPLORER_MODEL` (runtime's `load_dotenv` may have set them
  from a developer's `.env`), then sets `GOOGLE_API_KEY=test-adk-key`. ADK's function
  declarations depend on the API variant and on ADK feature flags, both read from the
  environment, so the snapshot is taken with all of them at their defaults.

  `capture_mesh_declarations() -> dict` builds `services.create_agent_mesh()` and returns, for
  `librarian`, `analyst`, `explorer`, `critic` in that order, keyed by agent name:
  `name`, `description`, `model` (the Gemini object's `.model`), `instruction_sha256` (sha256
  of `agent.instruction`), `output_key`, `output_schema` (`model_json_schema()` or None),
  `after_model_callbacks` (each callback's `__qualname__`), and `tools`: for each tool, in
  order, `{"class": type(tool).__name__, "name": tool.name, "declaration": ...}` where
  `declaration` is `tool._get_declaration().model_dump(mode="json", exclude_none=True)` for
  `FunctionTool` and `AgentTool`, and for `GoogleSearchTool` is
  `{"bypass_multi_tools_limit": tool.bypass_multi_tools_limit}`.
  `write_snapshot() -> None` writes it to `test/data/chat/adk_mesh_declarations.json`
  (`json.dumps(..., indent=2, sort_keys=True)` plus a trailing newline).

  ```python
  def test_every_agent_and_tool_declaration_matches_the_snapshot_taken_on_main(mesh_env):
      expected = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
      assert capture_mesh_declarations() == expected

  def test_the_snapshot_covers_every_agent_and_tool_of_the_mesh(mesh_env):
      snapshot = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
      assert list(snapshot) == ["Librarian", "Analyst", "Explorer", "Critic"]
      assert [len(snapshot[a]["tools"]) for a in snapshot] == [13, 1, 1, 4]
      assert [t["name"] for t in snapshot["Librarian"]["tools"][:3]] == ["Analyst", "Explorer", "Critic"]
      assert all(t["declaration"] for a in snapshot for t in snapshot[a]["tools"])
  ```

- [ ] **Step 3: Capture the snapshot on main**

  Run: `.venv/Scripts/python -c "import os; [os.environ.pop(k) for k in list(os.environ) if k.startswith(('ADK_','GOOGLE_GENAI_')) or k in ('LIBRARIAN_MODEL','ANALYST_MODEL','CRITIC_MODEL','GEMINI_MODEL','GROUNDING_MODEL','EXPLORER_MODEL')]; os.environ['GOOGLE_API_KEY']='test-adk-key'; from test.unit.test_adk_mesh_declarations import write_snapshot; write_snapshot()"`
  Expected: the JSON file exists. Read it: the specialist tools' declarations show the
  parameter ADK gives a specialist (appendix G left this unverified; Task 5 copies it from
  here). No key, path or reader data appears in it.

- [ ] **Step 4: Write the golden turn tests** in `test/unit/test_gemini_turn_golden.py`.

  Shared script (all invented text):
  ```python
  USER = UUID("00000000-0000-4000-8000-0000000000b1")
  CONVERSATION = UUID("00000000-0000-4000-8000-0000000000c1")
  TURN = UUID("00000000-0000-4000-8000-0000000000d1")
  HISTORY = [{"role": "user", "content": "Something gentle, please."},
             {"role": "assistant", "content": "Try The Quiet Orchard."}]
  NOTE = "[APP NOTE]\n- The Quiet Orchard\n[END APP NOTE]"
  MESSAGE = "Another like that?"
  REPLY = "Try The Lantern Keeper."
  ITEMS = [{"pitch_id": "p-1", "title": "The Lantern Keeper"}]

  def _script(s):
      s["Librarian"] = [calls([("Analyst", {"request": "gentle"})], usage(100, 10), CHAT_MODEL),
                        calls([("Critic", {"request": "rank"}), ("recall_pitches", {"description": "orchard"})],
                              usage(200, 20), CHAT_MODEL),
                        calls([("Explorer", {"request": "new gentle books"})], usage(300, 30), CHAT_MODEL),
                        text(REPLY, usage(400, 40), CHAT_MODEL)]
      s["Analyst"] = [text('{"tropes": ["found family"], "styles": [], "session_constraints": []}', usage(11, 1), CHAT_MODEL)]
      s["Critic"] = [calls([("check_reading_history", {"title": "The Lantern Keeper", "author": "A. Writer"})],
                           usage(21, 2), CHAT_MODEL),
                     text("1. The Lantern Keeper", usage(22, 2), CHAT_MODEL)]
      s["Explorer"] = [text("[]", usage(33, 3, tool_use=7), GROUNDING_MODEL)]
  ```
  The plan is built by hand: `TurnPlan(ctx=TurnContext(conversation_id=CONVERSATION,
  history=HISTORY), note=NOTE, turn_id=TURN)`. `services.log_grounded_search` is replaced by a
  list appender. Each test asserts no script entry is left over.

  ```python
  def test_a_scripted_turn_through_the_web_opener_streams_stores_and_meters_as_on_main(monkeypatch):
      # drives stream.sse_turn(plan, MESSAGE, USER, open_conversation=api_main._open_conversation)
      assert frames == [
          ("conversation", {"id": str(CONVERSATION), "started_new": False, "moved": False}),
          ("activity", {"kind": "agent", "detail": "Librarian"}),
          ("activity", {"kind": "tool", "detail": "Analyst"}),
          ("activity", {"kind": "tool", "detail": "Critic"}),
          ("activity", {"kind": "tool", "detail": "recall_pitches"}),
          ("activity", {"kind": "tool", "detail": "Explorer"}),
          ("text", {"text": REPLY}),
          ("recommendations", {"items": ITEMS}),
          ("done", {}),
      ]
      assert stored == [(CONVERSATION, "user", MESSAGE, None), (CONVERSATION, "assistant", REPLY, TURN)]
      assert row_tuples(rows) == sorted([
          ("gemini", CHAT_MODEL, 100, 10, USER, CONVERSATION, "app"),
          ("gemini", CHAT_MODEL, 200, 20, USER, CONVERSATION, "app"),
          ("gemini", CHAT_MODEL, 300, 30, USER, CONVERSATION, "app"),
          ("gemini", CHAT_MODEL, 400, 40, USER, CONVERSATION, "app"),
          ("gemini", CHAT_MODEL, 11, 1, USER, CONVERSATION, "app"),
          ("gemini", CHAT_MODEL, 21, 2, USER, CONVERSATION, "app"),
          ("gemini", CHAT_MODEL, 22, 2, USER, CONVERSATION, "app"),
          ("gemini", GROUNDING_MODEL, 40, 3, USER, CONVERSATION, "app"),
      ])
      seen = ToolSeen(USER, CONVERSATION, TURN, off_loop=True)
      assert recall_seen == [seen] and history_seen == [seen]   # Librarian's tool, the Critic's tool
      first = RECEIVED[0]
      assert first.agent == "Librarian"
      assert first.contents == [("user", ["Something gentle, please."]), ("model", ["Try The Quiet Orchard."]),
                                ("user", [compose_agent_message(NOTE, MESSAGE)])]
      assert sha256(first.system_instruction) == LIBRARIAN_SYSTEM_SHA256
      assert [line["caller"] for line in search_log] == ["adk.explorer"]
  ```
  `frames` is the parsed `(event, data)` list of the stream. `LIBRARIAN_SYSTEM_SHA256` is
  captured in Step 5.

  ```python
  def test_the_eval_opener_runs_the_same_turn_with_model_facts_first_on_every_agent(monkeypatch):
      # drives turn.run_turn(plan, MESSAGE, USER, open_conversation=runner.open_eval_conversation,
      #                      on_event=events.append-like), spying runtime.astart_conversation to keep its runner
      assert result.reply == REPLY and result.items == ITEMS
      assert stored == [(CONVERSATION, "user", MESSAGE, None), (CONVERSATION, "assistant", REPLY, TURN)]
      assert row_tuples(rows) == <the same eight rows>
      assert events == [("agent", "Librarian"), ("tool", "Analyst"), ("tool", "Critic"),
                        ("tool", "recall_pitches"), ("tool", "Explorer")]
      agents = runner_mod.attach_model_facts(spied_runner.agent)   # walk only; attaching twice adds nothing
      assert all(a.canonical_after_model_callbacks[0] is record_model_facts for a in agents)
  ```

  ```python
  def test_a_failing_model_call_reaches_the_caller_unwrapped_and_the_stream_logs_it_as_on_main(monkeypatch, caplog):
      boom = RuntimeError("scripted failure")
      # Librarian script: [boom]
      with pytest.raises(RuntimeError) as raised:
          asyncio.run(turn.run_turn(plan, MESSAGE, USER, open_conversation=api_main._open_conversation))
      assert raised.value is boom
      # then the same script through sse_turn:
      assert frames[-1] == ("error", {"detail": "The Librarian hit a problem. Please try again."})
      assert "done" not in [name for name, _ in frames]
      (record,) = [r for r in caplog.records if r.name == "agentic_librarian.chat.stream"]
      assert (record.levelname, record.getMessage(), record.exc_info[0]) == ("WARNING", "chat turn failed", RuntimeError)
      assert stored == [] and rows == []
  ```
  If ADK on main wraps or re-raises a different object, the assertion records what main does
  (for example `raised.value.__cause__ is boom`); that is the behaviour to keep.

  ```python
  def test_the_call_ceiling_raises_adks_own_error_and_the_eval_names_it_call_ceiling(monkeypatch):
      monkeypatch.setenv("ADK_MAX_LLM_CALLS", "3")
      # Librarian script: four copies of calls([("recall_pitches", {"description": "x"})], ...)
      with pytest.raises(Exception) as raised:
          asyncio.run(turn.run_turn(plan, MESSAGE, USER, open_conversation=api_main._open_conversation))
      error = raised.value
      assert type(error).__name__ == "LlmCallsLimitExceededError"
      assert type(error).__module__.startswith("google.adk.")
      step = Step.model_validate({"say": MESSAGE, "expect": {"move": "recommend"}})
      assert runner_mod._error_kind(step, error) == CALL_CEILING
      assert len([r for r in RECEIVED if r.agent == "Librarian"]) == 3
      assert len(SCRIPTS["Librarian"]) == 1   # the call ADK refused to make
      SCRIPTS["Librarian"].clear()
      assert stored == []
  ```
  If main makes a different number of calls before refusing, record main's numbers.

- [ ] **Step 5: Run on main and capture the system-instruction digest**

  Run: `.venv/Scripts/python -m pytest test/unit/test_gemini_turn_golden.py test/unit/test_adk_mesh_declarations.py -v`
  Expected: the snapshot tests PASS; the web-opener test fails only on the
  `LIBRARIAN_SYSTEM_SHA256` line. Put the printed digest into the constant and run again:
  all PASS.

  The expected frames, events and rows above were derived by reading the code, not by running
  it. If main produces something different (an extra `agent` event, a different call count),
  **main is the authority**: write main's values into the test and list each difference in
  the PR body. If main breaks a rule of the design (for example an event from inside a
  specialist), do not fix it here; report it.

- [ ] **Step 6: Prove the tests can fail.** Make each temporary edit, run the two files, see
  the named test fail, then revert:
  - change the Critic's `description` in `agents/services.py` -> the snapshot test fails;
  - remove `with metering_conversation(self.conversation_id):` in `agents/runtime.py`
    (dedent its body) -> the web-opener test fails on the rows' conversation id;
  - change the error detail text in `chat/stream.py` -> the failing-call test fails.

  Run: `git diff --exit-code src/` — Expected: no output.

- [ ] **Step 7: Lint, format, full unit suite, commit**

  ```bash
  uvx ruff check test/unit/adk_scripted.py test/unit/test_adk_mesh_declarations.py test/unit/test_gemini_turn_golden.py
  uvx ruff format test/unit/adk_scripted.py test/unit/test_adk_mesh_declarations.py test/unit/test_gemini_turn_golden.py
  .venv/Scripts/python -m pytest test/unit -q
  git add test/unit/adk_scripted.py test/unit/test_adk_mesh_declarations.py test/unit/test_gemini_turn_golden.py test/data/chat/adk_mesh_declarations.json
  git commit -m "test: pin the Gemini turn and ADK's tool declarations before the backend interface (#189)"
  ```
  Open PR A with this commit alone.

---

### Task 2: The interface: request, route, protocols, error type

**Files:**
- Create: `src/agentic_librarian/chat/backend.py`
- Test: `test/unit/test_chat_backend.py`

**Interfaces:**
- Consumes: nothing new.
- Produces (all in `agentic_librarian.chat.backend`, names are this plan's choice):
  - `KeySource = Literal["app", "reader"]`
  - `@dataclass(frozen=True) class Route: provider: str; key_source: KeySource`
  - `GEMINI_APP_ROUTE: Route = Route(provider="gemini", key_source="app")`
  - `@dataclass(frozen=True) class TurnRequest: user_id: str; session_id: str; history: list[dict]; on_event: Callable[[str, str], None] | None; route: Route`
  - `@runtime_checkable class ChatConversation(Protocol): async def asend(self, message: str) -> str; def close(self) -> None`
  - `@runtime_checkable class ChatBackend(Protocol): name: str; async def open(self, request: TurnRequest) -> ChatConversation`
  - `Opener = Callable[[TurnRequest], Awaitable[ChatConversation]]`
  - `ErrorKind = Literal["key_invalid", "key_no_permission", "no_credit", "spend_limit", "rate_limited", "provider_busy", "provider_error", "refused", "call_ceiling"]` and `ERROR_KINDS: frozenset[str]` (the same values)
  - `class ChatBackendError(Exception): def __init__(self, kind: ErrorKind, message: str, *, tools_ran: bool) -> None` with attributes `kind`, `tools_ran`, `message`

The kinds are appendix C's plus appendix H's `call_ceiling`. Stage 2 adds the token and
turn-time ceiling kinds when it builds them.

- [ ] **Step 1: Write the failing tests**

  ```python
  def test_the_gemini_app_route_names_gemini_on_the_apps_key():
      assert GEMINI_APP_ROUTE == Route(provider="gemini", key_source="app")

  def test_a_request_and_a_route_are_frozen():
      request = TurnRequest(user_id="u", session_id="ab", history=[], on_event=None, route=GEMINI_APP_ROUTE)
      with pytest.raises(dataclasses.FrozenInstanceError):
          request.route = Route(provider="claude", key_source="reader")
      with pytest.raises(dataclasses.FrozenInstanceError):
          GEMINI_APP_ROUTE.provider = "claude"

  def test_a_backend_error_carries_its_kind_whether_tools_ran_and_a_safe_message():
      error = ChatBackendError("rate_limited", "Anthropic is rate limiting this key.", tools_ran=False)
      assert (error.kind, error.tools_ran, error.message) == ("rate_limited", False, "Anthropic is rate limiting this key.")
      assert error.args == ("Anthropic is rate limiting this key.",)
      assert str(error) == "Anthropic is rate limiting this key."
      assert repr(error) == "ChatBackendError(kind='rate_limited', tools_ran=False, message='Anthropic is rate limiting this key.')"

  def test_a_backend_error_refuses_a_kind_outside_the_list():
      with pytest.raises(ValueError, match="unknown error kind"):
          ChatBackendError("oops", "x", tools_ran=False)

  def test_every_error_kind_is_listed_once():
      assert ERROR_KINDS == set(typing.get_args(ErrorKind))
      assert {"key_invalid", "no_credit", "spend_limit", "call_ceiling"} <= ERROR_KINDS

  def test_the_protocols_accept_a_conforming_object_and_refuse_others():
      class Conversation:
          async def asend(self, message: str) -> str: return "ok"
          def close(self) -> None: pass
      class Backend:
          name = "x"
          async def open(self, request): return Conversation()
      assert isinstance(Conversation(), ChatConversation) and isinstance(Backend(), ChatBackend)
      assert not isinstance(object(), ChatConversation)

  def test_importing_the_interface_loads_no_adk_and_no_agents():
      # subprocess, as test_importing_runner_suite_and_config_loads_no_adk does
      code = ("import sys\nimport agentic_librarian.chat.backend\n"
              "loaded = sorted(m for m in sys.modules if m.startswith(('google.adk', 'agentic_librarian.agents')))\n"
              "print(loaded)\nsys.exit(1 if loaded else 0)\n")
      done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120)
      assert done.returncode == 0, done.stdout + done.stderr
  ```

- [ ] **Step 2: Run them to see them fail**

  Run: `.venv/Scripts/python -m pytest test/unit/test_chat_backend.py -v`
  Expected: FAIL, `ModuleNotFoundError: agentic_librarian.chat.backend`.

- [ ] **Step 3: Implement `chat/backend.py`** with the interface above. Module docstring: the
  five rules every backend follows (design approach 1: events, tools from one source, usage,
  turn context, errors), in the design's words, and that ADK is not wrapped in stage 1. The
  error type's docstring states the adapter rule: raise it `from None`, never chain a provider
  exception (the request it carries can hold the key). Import only the standard library.

- [ ] **Step 4: Run them to see them pass**

  Run: `.venv/Scripts/python -m pytest test/unit/test_chat_backend.py -v`
  Expected: PASS.

- [ ] **Step 5: Check the no-change list, lint, format, full unit suite, commit**

  Run the no-change command from Global Constraints (expected: no output), then:
  ```bash
  uvx ruff check src/agentic_librarian/chat/backend.py test/unit/test_chat_backend.py
  uvx ruff format src/agentic_librarian/chat/backend.py test/unit/test_chat_backend.py
  .venv/Scripts/python -m pytest test/unit -q
  git add src/agentic_librarian/chat/backend.py test/unit/test_chat_backend.py
  git commit -m "feat: the chat backend contract: request, route, protocols, error type (#189)"
  ```

---

### Task 3: The backend registry and the Gemini adapter

**Files:**
- Modify: `src/agentic_librarian/chat/backend.py`
- Create: `src/agentic_librarian/agents/gemini_chat.py`
- Test: `test/unit/test_chat_backend.py`, `test/unit/test_gemini_chat_backend.py`

**Interfaces:**
- Consumes: Task 2's `TurnRequest`, `Route`, `ChatBackend`, `ChatConversation`.
- Produces:
  - in `chat.backend`: `def get_chat_backend(provider: str) -> ChatBackend` (raises
    `ValueError("unknown chat provider 'x' (registered: gemini)")`), `def chat_backend_names() -> tuple[str, ...]`,
    `async def open_backend(request: TurnRequest) -> ChatConversation` (opens
    `get_chat_backend(request.route.provider)`). The registry is a module-level mapping
    `{"gemini": ("agentic_librarian.agents.gemini_chat", "GeminiChatBackend")}` resolved with
    `importlib` on each call, so importing `chat.backend` never loads ADK; each call returns a
    new backend instance, so no state is shared between turns.
  - in `agentic_librarian.agents.gemini_chat` (choice):
    `class GeminiChatBackend: name = "gemini"; def __init__(self, *, build_runner: Callable[[], Runner] | None = None) -> None; async def open(self, request: TurnRequest) -> LibrarianConversation`.

`GeminiChatBackend.open` refuses a request whose route is not `GEMINI_APP_ROUTE` with
`ValueError` (stage 1 has no other Gemini route; a wrong route is a programming error, and
refusing it costs nothing). It then calls `runtime.astart_conversation(user_id=request.user_id,
runner=runner, session_id=request.session_id, history=request.history,
on_event=request.on_event)` with `runner = (self._build_runner or runtime.build_runner)()`.
Reach both through the module object (`from agentic_librarian.agents import runtime`, then
`runtime.build_runner`), never `from runtime import ...`: the golden tests and the eval
patch these names. It wraps nothing and catches nothing.

- [ ] **Step 1: Write the failing tests**

  In `test/unit/test_chat_backend.py`:
  ```python
  def test_gemini_is_the_only_registered_backend():
      assert chat_backend_names() == ("gemini",)

  def test_the_gemini_backend_is_the_adk_adapter():
      backend = get_chat_backend("gemini")
      assert backend.name == "gemini" and type(backend).__name__ == "GeminiChatBackend"
      assert isinstance(backend, ChatBackend)
      assert get_chat_backend("gemini") is not backend   # nothing shared between turns

  def test_an_unknown_provider_is_refused_by_name():
      with pytest.raises(ValueError, match="unknown chat provider 'claud'"):
          get_chat_backend("claud")

  def test_open_backend_opens_the_backend_the_route_names(monkeypatch):
      opened = []
      class Fake:
          name = "gemini"
          async def open(self, request): opened.append(request); return "conversation"
      monkeypatch.setattr(backend_mod, "get_chat_backend", lambda provider: Fake())
      request = TurnRequest(user_id="u", session_id="ab", history=[], on_event=None, route=GEMINI_APP_ROUTE)
      assert asyncio.run(open_backend(request)) == "conversation" and opened == [request]
  ```

  In `test/unit/test_gemini_chat_backend.py`, with a fake runner like `test_chat_rehydrate.py`'s
  `_FakeRunner` and a spy on `runtime.astart_conversation`:
  ```python
  def test_open_passes_every_request_field_to_astart_conversation(monkeypatch):
      on_event = lambda kind, detail: None
      request = TurnRequest(user_id="u1", session_id="ab12", history=HISTORY, on_event=on_event, route=GEMINI_APP_ROUTE)
      conversation = asyncio.run(GeminiChatBackend(build_runner=lambda: fake_runner).open(request))
      assert spy.calls == [dict(user_id="u1", runner=fake_runner, session_id="ab12", history=HISTORY, on_event=on_event)]
      assert conversation is spy.returned

  def test_open_builds_the_runner_with_runtime_build_runner_by_default(monkeypatch):
      monkeypatch.setattr(runtime, "build_runner", lambda: fake_runner)
      asyncio.run(GeminiChatBackend().open(request))
      assert spy.calls[0]["runner"] is fake_runner

  @pytest.mark.parametrize("route", [Route("claude", "app"), Route("gemini", "reader")])
  def test_open_refuses_a_route_it_cannot_serve_before_building_anything(route, monkeypatch):
      monkeypatch.setattr(runtime, "build_runner", lambda: pytest.fail("no runner may be built"))
      with pytest.raises(ValueError, match="cannot serve"):
          asyncio.run(GeminiChatBackend().open(replace(request, route=route)))
      assert spy.calls == []

  def test_an_error_while_opening_is_not_wrapped(monkeypatch):
      boom = RuntimeError("session store down")
      # spy raises boom
      with pytest.raises(RuntimeError) as raised:
          asyncio.run(GeminiChatBackend(build_runner=lambda: fake_runner).open(request))
      assert raised.value is boom and raised.value.__cause__ is None
  ```

- [ ] **Step 2: Run them to see them fail**

  Run: `.venv/Scripts/python -m pytest test/unit/test_chat_backend.py test/unit/test_gemini_chat_backend.py -v`
  Expected: FAIL (`ImportError` for `get_chat_backend`, `ModuleNotFoundError` for `gemini_chat`).

- [ ] **Step 3: Implement** the registry functions in `chat/backend.py` and
  `agents/gemini_chat.py` as specified. The adapter's docstring says it is today's ADK path
  unchanged, that Gemini's models stay environment-driven (read when the mesh is built), and
  that it raises what ADK raises.

- [ ] **Step 4: Run them to see them pass, plus the import test**

  Run: `.venv/Scripts/python -m pytest test/unit/test_chat_backend.py test/unit/test_gemini_chat_backend.py -v`
  Expected: PASS, including `test_importing_the_interface_loads_no_adk_and_no_agents`.

- [ ] **Step 5: No-change list, lint, format, full unit suite, commit**

  ```bash
  uvx ruff check src/agentic_librarian/chat/backend.py src/agentic_librarian/agents/gemini_chat.py test/unit/test_chat_backend.py test/unit/test_gemini_chat_backend.py
  uvx ruff format src/agentic_librarian/chat/backend.py src/agentic_librarian/agents/gemini_chat.py test/unit/test_chat_backend.py test/unit/test_gemini_chat_backend.py
  .venv/Scripts/python -m pytest test/unit -q
  git add src/agentic_librarian/chat/backend.py src/agentic_librarian/agents/gemini_chat.py test/unit/test_chat_backend.py test/unit/test_gemini_chat_backend.py
  git commit -m "feat: a registry of chat backends, with ADK registered as gemini (#189)"
  ```

---

### Task 4: The web chat and the eval open their turn through the request

The only task that changes a live path. The proof is that Task 1's golden tests pass with
their files unchanged.

**Files:**
- Modify: `src/agentic_librarian/chat/turn.py` (`TurnPlan`, `plan_turn`, `run_turn`)
- Modify: `src/agentic_librarian/api/main.py:16` (import) and `:484-486` (`_open_conversation`)
- Modify: `src/agentic_librarian/evals/runner.py:54` (`Opener`) and `:89-102` (`open_eval_conversation`)
- Modify (fake openers only): `test/unit/test_chat_turn.py`, `test/unit/test_chat_stream.py`,
  `test/unit/test_evals_runner.py`, `test/integration/test_chat_api.py` (lines 38, 90, 190,
  487, 527, 576), `test/integration/test_evals_runner_db.py` (its `open_conversation`)
- Test: `test/unit/test_chat_turn.py`, `test/unit/test_chat_stream.py`, `test/unit/test_evals_runner.py`

**Interfaces:**
- Consumes: `TurnRequest`, `GEMINI_APP_ROUTE`, `Route`, `ChatConversation`, `Opener`,
  `open_backend`, `GeminiChatBackend(build_runner=...)`.
- Produces:
  - `TurnPlan` gains a last field `route: Route = GEMINI_APP_ROUTE`. `plan_turn` returns
    `route=GEMINI_APP_ROUTE` on both of its paths (every turn runs on Gemini on Shelfwright's
    key until routing exists, #190); its signature does not change.
  - `run_turn(plan, message, user_id, *, open_conversation: Opener, on_event=None) -> TurnResult`:
    inside the existing `as_user`/`as_turn` block it builds
    `TurnRequest(user_id=str(user_id), session_id=plan.ctx.conversation_id.hex,
    history=plan.ctx.history, on_event=on_event, route=plan.route)` and calls
    `await open_conversation(request)`. Nothing else in `run_turn` moves.
  - `api.main._open_conversation(request: TurnRequest) -> ChatConversation`: returns
    `await backend.open_backend(request)`. The name stays: tests patch it.
  - `evals.runner.Opener` is `chat.backend.Opener`, imported at module level
    (`from agentic_librarian.chat.backend import Opener, TurnRequest`; Task 2's import test
    proves it loads no ADK and no `agents`);
    `open_eval_conversation(request: TurnRequest) -> Any` returns
    `await GeminiChatBackend(build_runner=_eval_runner).open(request)` where
    `_eval_runner() -> Runner` is `runtime.build_runner()` followed by
    `attach_model_facts(runner.agent)`. Both imports stay inside the functions, as today.
    `run_case` and `suite.py` do not change.

`chat/stream.py` does not change: its `open_conversation: Callable[..., Awaitable]` already
accepts the new opener, and it only passes it through.

- [ ] **Step 1: Re-shape the unit fakes, then write the new tests**

  Each fake opener takes one positional `request` instead of keywords. `test_chat_turn.py`'s
  `_open` records `request`; the existing
  `test_run_turn_opens_the_conversation_in_the_turn_with_the_stored_history` now asserts on it.
  New tests in `test/unit/test_chat_turn.py`:
  ```python
  def test_run_turn_opens_the_backend_with_one_request_carrying_the_plans_route(store):
      on_event = lambda kind, detail: None
      _run(store, on_event=on_event)
      ((request, context),) = store["open"]
      assert request == TurnRequest(user_id=str(_USER), session_id=_CONVERSATION.hex, history=_HISTORY,
                                    on_event=on_event, route=GEMINI_APP_ROUTE)
      assert context == (_USER, (_CONVERSATION, _TURN))   # opened inside the turn, as before

  def test_run_turn_passes_a_plans_own_route_through_unchanged(store):
      route = Route(provider="gemini", key_source="app")
      asyncio.run(turn.run_turn(replace(_plan(), route=route), "hi", _USER, open_conversation=store["open_conversation"]))
      assert store["open"][0][0].route is route

  def test_run_turn_opens_the_plans_own_conversation_when_it_was_moved_or_continued(store):
      other = uuid4()
      ctx = transcript.TurnContext(conversation_id=other, history=[{"role": "user", "content": "older"}], moved=True)
      asyncio.run(turn.run_turn(turn.TurnPlan(ctx=ctx, note="", turn_id=_TURN), "hi", _USER,
                                open_conversation=store["open_conversation"]))
      request = store["open"][0][0]
      assert (request.session_id, request.history) == (other.hex, [{"role": "user", "content": "older"}])
      assert [m[0][0] for m in store["messages"]] == [other, other]

  def test_a_first_turn_sends_an_empty_history(store):
      ctx = transcript.TurnContext(conversation_id=_CONVERSATION, history=[], started_new=True)
      asyncio.run(turn.run_turn(turn.TurnPlan(ctx=ctx, note="", turn_id=_TURN), "hi", _USER,
                                open_conversation=store["open_conversation"]))
      assert store["open"][0][0].history == []

  def test_a_plan_built_without_a_route_runs_on_gemini_on_the_apps_key():
      assert _plan().route == GEMINI_APP_ROUTE
  ```
  Extend `test_plan_turn_uses_the_active_conversation_and_its_note` and
  `test_plan_turn_continues_the_conversation_the_reader_asked_for` with
  `assert plan.route == GEMINI_APP_ROUTE`.

  In `test/unit/test_chat_stream.py` (Review Focus 3), driving the real `api_main._open_conversation`:
  ```python
  def test_a_route_to_an_unknown_provider_ends_the_stream_with_the_generic_error(store, monkeypatch, caplog):
      monkeypatch.setattr(runtime, "build_runner", lambda: pytest.fail("no runner may be built"))
      plan = replace(_plan(), route=Route(provider="claud", key_source="app"))
      frames = <collect sse_turn(plan, "hi", _USER, open_conversation=api_main._open_conversation)>
      assert [name for name, _ in frames] == ["conversation", "error"]
      assert frames[-1][1] == {"detail": "The Librarian hit a problem. Please try again."}
      assert store["recorded"] == []
      assert any(r.getMessage() == "chat turn failed" and r.exc_info[0] is ValueError for r in caplog.records)
  ```

  In `test/unit/test_evals_runner.py`, re-shape `FakeApp.open_conversation(self, request)` (read
  `request.user_id`) and the three inline openers (`never_answers`, `opener`, `runaway`) to take
  `request`. Add:
  ```python
  def test_the_eval_opener_opens_through_the_gemini_backend_with_model_facts(monkeypatch):
      monkeypatch.setattr(runtime, "build_runner", lambda: fake_runner)      # fake root agent with no tools
      monkeypatch.setattr(runtime, "astart_conversation", spy)
      asyncio.run(runner.open_eval_conversation(request))
      assert spy.calls == [dict(user_id=request.user_id, runner=fake_runner, session_id=request.session_id,
                                history=request.history, on_event=request.on_event)]
      assert fake_runner.agent.canonical_after_model_callbacks[0] is record_model_facts
  ```
  (Build the fake root agent as `LlmAgent.model_construct(name="Librarian", tools=[])` if a plain
  namespace does not satisfy `attach_model_facts`.)

- [ ] **Step 2: Run them to see them fail**

  Run: `.venv/Scripts/python -m pytest test/unit/test_chat_turn.py test/unit/test_chat_stream.py test/unit/test_evals_runner.py -v`
  Expected: FAIL. The re-shaped fakes receive keywords (`TypeError: ... unexpected keyword
  argument 'user_id'`), and `TurnPlan` has no `route`.

- [ ] **Step 3: Implement** the `turn.py`, `api/main.py` and `evals/runner.py` changes in the
  Interfaces block. Update `run_turn`'s docstring for `open_conversation` ("Opens the
  backend conversation for this turn; called with one `TurnRequest` and returns a
  `ChatConversation`. A backend's `open` is one.") and `run_case`'s docstring for its
  `open_conversation` argument. Remove `api/main.py`'s now-unused imports of
  `astart_conversation` and `LibrarianConversation`. Do not touch `chat/stream.py`.

- [ ] **Step 4: Run the changed tests and the golden tests**

  Run: `.venv/Scripts/python -m pytest test/unit/test_chat_turn.py test/unit/test_chat_stream.py test/unit/test_evals_runner.py test/unit/test_evals_suite.py test/unit/test_gemini_turn_golden.py test/unit/test_adk_mesh_declarations.py test/unit/test_subagent_usage_metering.py test/unit/test_chat_rehydrate.py -v`
  Expected: PASS. The eval's proof is in this list: `test_evals_runner.py` (including
  `test_a_turn_that_hits_the_model_call_ceiling_is_recorded_as_such`,
  `test_importing_runner_suite_and_config_loads_no_adk`,
  `test_adk_spans_reach_the_case_trace_with_the_facts_record_model_facts_stamps`, which runs
  the real default opener in its own process), `test_evals_suite.py`, and the golden
  `test_the_eval_opener_runs_the_same_turn_with_model_facts_first_on_every_agent`.

- [ ] **Step 5: Re-shape the integration fakes**

  Rule 5 of `CLAUDE.md`: a re-seamed boundary breaks CI-only suites first. Find every patch
  of the old seam:

  Run: `git grep -n "_open_conversation\|open_conversation=\|open_eval_conversation" -- test/`
  Change each fake in `test/integration/test_chat_api.py` (six openers; the one at line 487,
  `async def _open(*, on_event, **kwargs)`, becomes `async def _open(request)` and reads
  `request.on_event`) and `test/integration/test_evals_runner_db.py` to take `request`. Then:

  Run: `.venv/Scripts/python -m pytest test/integration/test_chat_api.py test/integration/test_evals_runner_db.py --collect-only -q`
  Expected: collected, no errors. They execute only in CI (`db_integration`); if the compose
  database is up locally, run them with `POSTGRES_HOST=localhost`. Say in the PR which you did.

- [ ] **Step 6: No-change list, lint, format, full unit suite, commit**

  Run the no-change command (expected: no output; this is the check that the golden files and
  `chat/stream.py` were not touched). Then:
  ```bash
  uvx ruff check src/agentic_librarian/chat/turn.py src/agentic_librarian/api/main.py src/agentic_librarian/evals/runner.py test/unit/test_chat_turn.py test/unit/test_chat_stream.py test/unit/test_evals_runner.py test/integration/test_chat_api.py test/integration/test_evals_runner_db.py
  uvx ruff format <the same files>
  .venv/Scripts/python -m pytest test/unit -q
  git add <the same files>
  git commit -m "refactor: the web chat and the eval open each turn's backend with one request (#189)"
  ```

---

### Task 5: The tool registry, a second list beside `agents/services.py`

Can run beside Tasks 2 to 4.

**Files:**
- Create: `src/agentic_librarian/agents/tool_registry.py`
- Create: `test/unit/adk_tools.py`
- Test: `test/unit/test_tool_registry.py`

**Interfaces:**
- Consumes: the functions `agents/services.py` imports from `mcp.server`; Task 1's snapshot
  for the specialist tools' parameter.
- Produces (in `agentic_librarian.agents.tool_registry`, names are this plan's choice):
  - `@dataclass(frozen=True) class FunctionToolSpec: fn: Callable[..., Any]` (property `name -> str` = `fn.__name__`)
  - `@dataclass(frozen=True) class AgentToolSpec: name: str; description: str`
  - `@dataclass(frozen=True) class WebSearchSpec: pass`
  - `ToolSpec = FunctionToolSpec | AgentToolSpec | WebSearchSpec`
  - `@dataclass(frozen=True) class ParameterSpec: name: str; required: bool; annotation: Any`
  - `@dataclass(frozen=True) class ToolDeclaration: name: str; description: str; parameters: tuple[ParameterSpec, ...]`
  - `SPECIALIST_PARAMETERS: tuple[ParameterSpec, ...]`, copied from what Task 1's snapshot shows
    ADK declares for `AgentTool` (expected `(ParameterSpec("request", True, str),)`; the
    snapshot decides)
  - `AGENT_TOOLS: Mapping[str, tuple[ToolSpec, ...]]` keyed `"Librarian"`, `"Analyst"`,
    `"Critic"`, `"Explorer"`, each tuple in the order `services.py` lists the tools
    (Librarian: the three specialists as `AgentToolSpec` with the descriptions the three
    `LlmAgent`s carry, then its ten function tools; Analyst: `get_user_trope_preferences`;
    Critic: its four; Explorer: `WebSearchSpec()`)
  - `def declaration(spec: FunctionToolSpec | AgentToolSpec) -> ToolDeclaration`: name; the
    description ADK reads (`fn.__doc__` for a function, as ADK 2.14.1 keeps the raw docstring;
    the comparison test is the arbiter); one `ParameterSpec` per signature parameter, required
    when it has no default (`SPECIALIST_PARAMETERS` for an `AgentToolSpec`)
  - in `test/unit/adk_tools.py`: `def adk_declaration(tool) -> ToolDeclaration` reading
    `tool._get_declaration()` (properties from `parameters` or `parameters_json_schema`,
    whichever ADK filled; `annotation=None`, since only names, required fields and the
    description are compared here)

The module imports no ADK. Stage 2 builds Claude's JSON schemas from it; stage 1 nothing
reads it outside tests. ADK reading its tools from this registry is a later PR (appendix J).
The command-line backend's `claude_tools.py` keeps its own copies (it is untouched).

- [ ] **Step 1: Write the failing tests** in `test/unit/test_tool_registry.py` (use Task 1's
  `mesh_env` behaviour: clear `ADK_*` and `GOOGLE_GENAI_*`, dummy `GOOGLE_API_KEY`):
  ```python
  AGENTS = {"Librarian": "librarian", "Analyst": "analyst", "Critic": "critic", "Explorer": "explorer"}

  def test_the_registry_names_the_same_agents_as_the_mesh():
      assert set(AGENT_TOOLS) == {a.name for a in create_agent_mesh().values()}

  @pytest.mark.parametrize("agent", AGENTS)
  def test_each_agents_tools_match_adk_tool_by_tool(agent, mesh_env):
      adk_tools = create_agent_mesh()[AGENTS[agent]].tools
      specs = AGENT_TOOLS[agent]
      assert [type(t).__name__ for t in adk_tools] == [_ADK_CLASS[type(s)] for s in specs]
      for tool, spec in zip(adk_tools, specs, strict=True):
          if isinstance(spec, FunctionToolSpec):
              assert tool.func.__wrapped__ is spec.fn          # the same function, so the same signature
          if not isinstance(spec, WebSearchSpec):
              ours, theirs = declaration(spec), adk_declaration(tool)
              assert (ours.name, ours.description) == (theirs.name, theirs.description)
              assert [(p.name, p.required) for p in ours.parameters] == [(p.name, p.required) for p in theirs.parameters]

  def test_the_explorer_holds_web_search_and_nothing_else():
      assert AGENT_TOOLS["Explorer"] == (WebSearchSpec(),)

  def test_the_specialist_parameters_are_what_adk_declares(mesh_env):
      snapshot = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
      analyst_tool = snapshot["Librarian"]["tools"][0]
      # names and required fields as the snapshot records them for the Analyst AgentTool
      schema = analyst_tool["declaration"].get("parameters") or analyst_tool["declaration"]["parameters_json_schema"]
      required = set(schema.get("required", []))
      assert [(p.name, p.required) for p in SPECIALIST_PARAMETERS] == [(n, n in required) for n in schema["properties"]]

  def test_importing_the_registry_loads_no_adk():
      # subprocess; sys.modules has no 'google.adk*' after importing agentic_librarian.agents.tool_registry
  ```
  `_ADK_CLASS = {FunctionToolSpec: "FunctionTool", AgentToolSpec: "AgentTool", WebSearchSpec: "GoogleSearchTool"}`.
  A tool added to, removed from or reordered in `services.py` without the registry fails
  `test_each_agents_tools_match_adk_tool_by_tool`; that is the point of the test.

- [ ] **Step 2: Run them to see them fail**

  Run: `.venv/Scripts/python -m pytest test/unit/test_tool_registry.py -v`
  Expected: FAIL, `ModuleNotFoundError: agentic_librarian.agents.tool_registry`.

- [ ] **Step 3: Implement** `agents/tool_registry.py` and `test/unit/adk_tools.py`. The
  module docstring says why there are two lists in stage 1 (appendix J: `services.py` must not
  change before the comparison; the test keeps them in step) and that the order matters
  (it is the order the model sees).

- [ ] **Step 4: Run them to see them pass**

  Run: `.venv/Scripts/python -m pytest test/unit/test_tool_registry.py test/unit/test_agent_services.py -v`
  Expected: PASS. If a description differs only by whitespace normalisation that ADK applies,
  make `declaration` apply the same normalisation and say why in a comment; do not change
  `services.py` or the tools' docstrings.

- [ ] **Step 5: No-change list, lint, format, full unit suite, commit**

  ```bash
  uvx ruff check src/agentic_librarian/agents/tool_registry.py test/unit/adk_tools.py test/unit/test_tool_registry.py
  uvx ruff format src/agentic_librarian/agents/tool_registry.py test/unit/adk_tools.py test/unit/test_tool_registry.py
  .venv/Scripts/python -m pytest test/unit -q
  git add src/agentic_librarian/agents/tool_registry.py test/unit/adk_tools.py test/unit/test_tool_registry.py
  git commit -m "feat: the chat agents' tool registry, compared with ADK's tool by tool (#189)"
  ```

---

### Task 6: The conformance suite on the Gemini backend, and the ADR

**Files:**
- Create: `test/unit/chat_conformance.py`
- Create: `test/unit/conformance_gemini.py`
- Create: `test/unit/test_chat_backend_conformance.py`
- Modify: `docs/project_notes/decisions.md` (new ADR, next free number: ADR-098 on main
  today; check open PRs for a reserved number first), `docs/project_notes/key_facts.md`

**Interfaces:**
- Consumes: `TurnRequest`, `TurnPlan`, `run_turn`, `get_chat_backend`, `GEMINI_APP_ROUTE`,
  `tool_registry.AGENT_TOOLS` / `declaration`, `adk_tools.adk_declaration`, Task 1's
  `adk_scripted` helpers, `evals.runner.CALL_CEILING_ERROR`.
- Produces (test-side; stage 2 adds `conformance_claude.py` beside it):
  - in `chat_conformance.py`, backend-neutral script steps:
    `Reply(text: str, input_tokens: int, output_tokens: int)`,
    `CallTools(calls: tuple[tuple[str, dict], ...], input_tokens: int, output_tokens: int)`,
    `Fail(error: Exception)`, `BLOCK` and `FOREVER(call: tuple[str, dict])` (answers every call
    with that tool call);
    `class BackendHarness(Protocol)` with `name: str`, `vendor: str`, `assistant_role: str`
    (the role the model sees for a stored assistant message), `handed_a_credential: bool`,
    `install(monkeypatch) -> None`, `model_for(agent: str) -> str`,
    `backend() -> ChatBackend`, `script(agent: str, steps: list) -> None`,
    `received() -> list[Received]`, `declared_tools(agent: str) -> list[ToolDeclaration]`,
    `classify(error: BaseException) -> str | None`, `set_call_ceiling(n: int) -> None`;
    `async def drive_turn(harness, *, user_id: UUID, conversation_id: UUID, turn_id: UUID, history: list[dict], note: str, message: str, outcome: TurnOutcome | None = None) -> TurnOutcome`
    running `run_turn(plan, message, user_id, open_conversation=..., on_event=events.append-like)`
    where the opener is `harness.backend().open` wrapped only to count `close` calls, catching
    the turn's exception into `error`. `TurnOutcome(reply: str | None, events: list[tuple[str, str]],
    stored: list[tuple], rows: list, tool_seen: dict[str, list[ToolSeen]], closed: int,
    error: BaseException | None)`. Recorders for `recall_pitches`, `get_to_read_list` and
    `check_reading_history` are installed by `harness.install`; usage and transcript capture
    come from `adk_scripted`'s `capture_usage` and `capture_transcript` (backend-neutral: they
    patch app modules, not ADK).
  - Constants: `HISTORY_USER_FIRST` (user, assistant), `HISTORY_ASSISTANT_FIRST` (assistant,
    user, assistant), `NOTE`, `MESSAGE`, `REPLY`, `RENDERED = {"Librarian":
    prompts.render_librarian("adk"), "Analyst": prompts.ANALYST_INSTRUCTION, "Critic":
    prompts.CRITIC_INSTRUCTION, "Explorer": prompts.EXPLORER_INSTRUCTION}` (stage 2 gives the
    Claude harness its own Librarian rendering).
  - in `conformance_gemini.py`: `class GeminiHarness` implementing it on `ScriptedGemini`
    (vendor `"gemini"`; `assistant_role = "model"`; `classify` is the eval's class-name rule:
    `"call_ceiling"` when a class in the error's MRO is named `CALL_CEILING_ERROR`;
    `set_call_ceiling` sets `ADK_MAX_LLM_CALLS`; `declared_tools` maps the built mesh's tools
    through `adk_declaration`, skipping `GoogleSearchTool`; `handed_a_credential = False`;
    `install` calls `adk_scripted.scripted` and `record_tool`).
  - in the test module: a `harness` fixture parametrized over `HARNESSES = [GeminiHarness]`.

- [ ] **Step 1: Write the conformance tests**, one per appendix H item, each taking `harness`:

  ```python
  def test_1_each_agents_tools_are_the_registrys(harness):
      for agent, specs in AGENT_TOOLS.items():
          declared = [(d.name, d.description, [(p.name, p.required) for p in d.parameters]) for d in harness.declared_tools(agent)]
          expected = [(d.name, d.description, [(p.name, p.required) for p in d.parameters])
                      for d in (declaration(s) for s in specs if not isinstance(s, WebSearchSpec))]
          assert declared == expected

  def test_2_each_agents_instruction_carries_its_prompt_file_text(harness, monkeypatch):
      # a turn that reaches all four agents; for each Received of agent X:
      assert RENDERED[X] in received.system_instruction
      # RENDERED: Librarian -> prompts.render_librarian("adk"); Analyst/Explorer/Critic -> the prompts.*_INSTRUCTION constants

  def test_3_tools_see_the_reader_conversation_and_turn_everywhere(harness, monkeypatch):
      # Librarian: CallTools((recall_pitches, ...), (get_to_read_list, ...)) in ONE step (parallel), then Critic,
      # whose own step calls check_reading_history; each recorder runs in a worker thread
      assert outcome.tool_seen == {name: [ToolSeen(USER, CONVERSATION, TURN, off_loop=True)]
                                   for name in ("recall_pitches", "get_to_read_list", "check_reading_history")}

  def test_two_turns_at_once_keep_their_own_context_and_rows(harness, monkeypatch):
      # Review Focus 1: two run_turns under asyncio.gather, readers A and B, distinct conversations and turns,
      # each Librarian calling recall_pitches once; scripts keyed so each turn gets its own answers
      assert sorted(seen) == sorted([ToolSeen(A, CONV_A, TURN_A, True), ToolSeen(B, CONV_B, TURN_B, True)])
      assert {(r.user_id, r.conversation_id) for r in rows} == {(A, CONV_A), (B, CONV_B)}
      assert len(rows) == <model calls made by both turns>

  def test_4_the_app_note_reaches_the_model_and_no_stored_message(harness, monkeypatch):
      librarian_first = [r for r in received if r.agent == "Librarian"][0]
      assert librarian_first.contents[-1] == ("user", [compose_agent_message(NOTE, MESSAGE)])
      assert outcome.stored == [(CONVERSATION, "user", MESSAGE, None), (CONVERSATION, "assistant", REPLY, TURN)]
      assert all(NOTE not in content for _, _, content, _ in outcome.stored)

  @pytest.mark.parametrize("history", [HISTORY_USER_FIRST, HISTORY_ASSISTANT_FIRST])
  def test_5_history_arrives_in_order(harness, monkeypatch, history):
      expected = [("user" if m["role"] == "user" else harness.assistant_role, [m["content"]]) for m in history]
      assert librarian_first.contents[:-1] == expected

  def test_6_events_name_the_librarian_once_and_each_of_its_tools(harness, monkeypatch):
      assert outcome.events == [("agent", "Librarian"), ("tool", "Analyst"), ("tool", "Critic"),
                                ("tool", "recall_pitches"), ("tool", "Explorer")]   # nothing from inside a specialist

  def test_7_one_usage_row_per_model_call_and_a_failed_write_keeps_the_turn(harness, monkeypatch):
      assert sorted((r.vendor, r.model, r.key_source, r.conversation_id, r.user_id) for r in outcome.rows) == sorted(
          (harness.vendor, harness.model_for(r.agent), "app", CONVERSATION, USER) for r in received)
      # second turn with core.usage.db_manager raising on get_session:
      assert failing.reply == REPLY and failing.error is None

  def test_8_the_reply_is_the_librarians_final_text_or_the_placeholder(harness, monkeypatch):
      assert outcome.reply == REPLY
      assert empty.reply == "(no response)"      # Librarian script: Reply("", ...)

  def test_9_a_model_that_never_stops_is_cut_off_at_the_call_ceiling(harness, monkeypatch):
      harness.set_call_ceiling(3)
      # Librarian: FOREVER(("recall_pitches", {"description": "x"}))
      assert harness.classify(outcome.error) == "call_ceiling"
      assert len([r for r in received if r.agent == "Librarian"]) <= 3
      assert outcome.stored == []

  def test_10_cancelling_the_turn_stops_further_model_calls(harness, monkeypatch):
      # Librarian: [BLOCK]; start drive_turn as a task, wait until one call was received, cancel it,
      # then yield to the loop ten times
      with pytest.raises(asyncio.CancelledError):
          await task
      assert len(harness.received()) == 1 and outcome.closed == 1

  def test_11_a_provider_failure_carries_no_secret(harness):
      if not harness.handed_a_credential:
          pytest.skip("this backend is handed no credential in this arc (appendix H, item 11)")

  def test_12_the_spans_produce_the_expected_eval_records(harness):
      if harness.name == "gemini":
          pytest.skip("run in its own process by test_evals_runner.py::"
                      "test_adk_spans_reach_the_case_trace_with_the_facts_record_model_facts_stamps")

  def test_13_close_twice_is_harmless(harness, monkeypatch):
      conversation = asyncio.run(harness.backend().open(request))
      conversation.close(); conversation.close()
  ```
  In these sketches `received` is `harness.received()` and `librarian_first` its first
  Librarian entry. `drive_turn` takes an optional `outcome: TurnOutcome | None = None`, fills
  it as the turn runs and returns it; it catches `Exception` into `outcome.error` and lets
  `CancelledError` propagate, so item 10 passes its own `outcome` and reads it after the
  cancelled task has raised.

- [ ] **Step 2: Run them**

  Run: `.venv/Scripts/python -m pytest test/unit/test_chat_backend_conformance.py -v`
  Expected: items 1 to 10 and 13 PASS on the Gemini backend; 11 and 12 SKIP with the reasons
  above.

  These are conformance checks of existing behaviour, so they are expected to pass once the
  harness works. If one fails on ADK, that is a finding about today's Gemini path, which this
  stage must not change. Two are uncertain from reading the code: item 5 with a history that
  starts with an assistant message (ADK may drop or move a leading `model` turn) and item 10
  (whether ADK starts another call after cancellation). Do not change `runtime.py` or
  `services.py` to make one pass: mark that parametrization `xfail(strict=True)` with the
  observed behaviour as its reason, and report it to the owner in the PR body. Stage 2's Claude
  adapter must still meet the rule.

- [ ] **Step 3: Prove the suite can fail.** Temporarily, in a scratch copy of
  `conformance_gemini.py`, make `declared_tools` drop the last tool -> item 1 fails; make
  `vendor` `"anthropic"` -> item 7 fails. Revert. `git diff --exit-code src/` -> no output.

- [ ] **Step 4: Write the ADR and the key fact**

  ADR (next free number), "The chat backend interface (stage 1 of the Claude backend)":
  context (#189, the design and its stage 1); decision (the module names and where they live;
  the request goes to the opener as one object, and a backend's `open` is an opener; the
  route is fixed to `GEMINI_APP_ROUTE` by `plan_turn` until #190 routes; the registry is
  lazy so `chat/` and the eval load no ADK; ADK is not wrapped; the tool registry is a second
  list compared tool by tool; the conformance suite and its harnesses; the golden tests and
  that they must never be edited to make a refactor pass); relation to `agents/backends/` and
  `AGENT_BACKEND` (the section above, including the two meanings of `claude` from stage 2);
  residuals (stage 1 compares tool names, required fields and descriptions, and function
  identity, not parameter types, which stage 2's schema generator must test against the
  snapshot; `LibrarianConversation.close`'s docstring still cites `BackendConversation`; the
  eval's `backend = "adk"` name; any conformance item marked `xfail` in Step 2); what was
  executed locally and what CI is the gate for (the `db_integration` fakes).
  `key_facts.md`: one entry saying where the interface, the Gemini adapter, the tool registry,
  the golden tests and the conformance suite live.

- [ ] **Step 5: Whole-branch check, lint, format, full unit suite, commit**

  Run the no-change command from Global Constraints (expected: no output), and
  `git diff --stat $(git merge-base HEAD origin/main)` to read every changed file once more.
  ```bash
  uvx ruff check test/unit/chat_conformance.py test/unit/conformance_gemini.py test/unit/test_chat_backend_conformance.py
  uvx ruff format test/unit/chat_conformance.py test/unit/conformance_gemini.py test/unit/test_chat_backend_conformance.py
  .venv/Scripts/python -m pytest test/unit -q
  git add test/unit/chat_conformance.py test/unit/conformance_gemini.py test/unit/test_chat_backend_conformance.py docs/project_notes/decisions.md docs/project_notes/key_facts.md
  git commit -m "test: the chat backend conformance suite, run on the Gemini backend; ADR (#189)"
  ```
  Before PR B is marked ready: the repo's adversarial review pass (`CLAUDE.md` rule 8),
  chartered on what tests cannot see here: a turn cancelled while the backend is being looked
  up or opened, two turns at once sharing a backend instance or module state, and an import
  that pulls ADK into the eval's process before `configure_tracing`.
