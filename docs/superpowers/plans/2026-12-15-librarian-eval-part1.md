# Librarian Eval Suite, Part 1 (database, runner, code scorers, first baseline) Implementation Plan

> **As built (2026-12-15, after the final-review fix wave).** Where this plan and the code
> differ, the code and ADR-095 (`docs/project_notes/decisions.md`) are right:
>
> - **Files not in the File Structure table:** `evals/suite.py` (`run_suite`, with the extra
>   keyword arguments `keep_database`, `scorers`, `prices_path`, `ledger` and `personas_dir`;
>   it is not in `runner.py`), `evals/cli_db.py` (the `db` and `readers` commands),
>   `evals/terminal.py` (the only log lines `run` shows on the terminal), `evals/constants.py`
>   (real-reader keys, repo paths, the read-only session option), `evals/errors.py`
>   (`EvalInputError`, `CasesStillRunningError`), `evals/usage_check.py` (the usage-table
>   cross-check) and `evals/cases/explorer.toml`.
> - **Task 2's interfaces** were superseded by the controller's COPY ruling: no `pg_dump`;
>   `plan_copy` / `TableCopy`, binary `COPY` through the driver, columns read from prod, the
>   schema from the repo's migrations at prod's revision.
> - **Task 3's example date:** `seeded_on=2026-12-15`, `days_ago=800` gives 2024-10-06, not
>   2024-10-07.
> - **Task 4 Step 6** (copying the real readers) was run by the controller under the owner's
>   clearance, not by the owner.
> - `Prices` and `ModelPrice` carry `source` and `read_on` (and `ModelPrice` an optional
>   `cached_input_per_million_usd`).
> - `Pick.position` counts from 0; press steps' `pick` and `of_step` count from 1.
> - The guard also fingerprints the server for Cloud SQL (its `cloudsql*` roles and
>   settings) before any DDL: the prod proxy's URL looks local.
> - Tests are `test/unit/test_evals_*.py` and `test/integration/test_evals_*`.
> - The ADR is ADR-095.
> - **Scorer changes in the fix wave:** `why_grounded` judges the reasons the model sent (the
>   stored ones are pre-filtered by the app); new rate `reasons_given`; `no_held_back` fails a
>   To Read book only on a `recommend` step that did not read the list; case fragments match
>   at a word start (`=word` for a whole word); `constraints_in_picks` treats a pick with no
>   genres as not checkable; `no_already_read` also matches a read book's title;
>   `cost_and_speed` prices through `config.price_call` and adds `unpriced_model_calls` and
>   `rerouted_model_calls`. Steps carry an `error_kind`; model calls carry
>   `cached_input_tokens`.

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A repeatable suite that runs scripted reader cases through the real chat Librarian on a local copy of the catalog, records what happened, scores it with code scorers, and produces the first baseline report.

**Architecture:** A new package `agentic_librarian.evals`. A run creates its own Postgres database from a template built from a prod catalog snapshot; each case gets a fresh copy of its reader. The runner drives the same turn code the web chat uses, inside one MLflow trace per case, then builds plain "turn records" from the trace and the database. Scorers are pure functions over turn records, wrapped for `mlflow.genai.evaluate`.

**Tech Stack:** Python 3.11, MLflow 3.18.1, google-adk 2.14.1, google-genai 2.34.0, SQLAlchemy, Postgres 16 with pgvector, pydantic v2, pytest. Data files are TOML (stdlib `tomllib`).

**Spec:** `docs/superpowers/specs/2026-12-15-librarian-eval-suite-design.md` (approved 2026-12-15). Read its "Spike results" section before Task 7.

**Scope:** design "Order of work" steps 2 to 4. Part 2 (LLM judges, hold-out grader, the owner's labelling pass, comparison report, the "Interactions on" configuration) gets its own plan once this one has produced a baseline, because its shapes depend on the turn records built here.

## Global Constraints

- **Never touch prod from the runner.** Every entry point that opens a database connection first calls `assert_eval_database` (Task 1). Only the snapshot and real-reader copy commands read prod, read-only, and each run of them needs the owner's go-ahead.
- **Reader data stays local.** The two real readers exist only in the eval template database and the local MLflow store. Nothing naming a book, author or person from their data goes into the repo, CI, issues, PRs, logs printed to a terminal an assistant reads, or test fixtures. Commands that touch their data print counts only. Their cases contain no titles.
- **No exact-trajectory assertions.** Expectations are sets and properties.
- **Tracing settings are mandatory and fail silently when missing** (spike): `MLFLOW_USE_DEFAULT_TRACER_PROVIDER=false`, `OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=SPAN_ONLY`, `MLFLOW_GENAI_EVAL_SKIP_TRACE_VALIDATION=true`, `mlflow.gemini.autolog(disable=True)`, one experiment per process, set before the first ADK span.
- **Budget (owner):** $15 for one comparison, $60 a month. The runner refuses to start over the cap.
- **Code review before compute:** no paid run beyond the three-case smoke until the whole harness has been reviewed (Task 12).
- **No new dependencies.** If a step seems to need one, stop and bring it to the owner with pros and cons.
- **Low-memory host:** focused tests while building; CI is the full-suite gate. Paid tests are marked `live`; tests needing Postgres are marked `db_integration`.
- **House rules:** `CLAUDE.md` (assert every side effect; pg-only models, compile-inspect locally and execute in CI; ruff check and format; type hints; Google docstrings; comments say why).
- **Where it runs:** the harness reads `DATABASE_URL` and `MLFLOW_TRACKING_URI` and must not depend on the host OS. The spike ran from the Windows venv against the compose `db` and `mlflow` services; the WSL dev container must work the same way.

## Review Focus

1. **A turn fails mid-case** (model error, timeout, tool exception). Expected: the case is recorded as errored with the error text, its scorers report "not scored" (never pass), and the suite continues. → Task 9 `test_case_error_is_recorded_and_suite_continues`.
2. **A press names a pick that is not there** (the Librarian presented two books and the case presses the third, or the pick was refused). Expected: the step is recorded as "not applicable", expectations that depend on it are "not checkable", nothing crashes. → Task 9 `test_press_on_missing_pick_is_not_applicable`.
3. **The database is not an eval database** (`DATABASE_URL` points at the dev or prod database, or a URL whose name starts with `eval_` but whose server reports another name). Expected: refusal before any write. → Task 1 `test_guard_checks_the_connected_database_name`.
4. **A book has no tropes or styles** (discovered during the case). Expected: scorers that read them report "not checkable", never pass. → Task 10 `test_untagged_book_is_not_checkable`.
5. **A persona's book is missing from a new snapshot.** Expected: seeding lists every unresolved title and fails when more than 5% of a persona's history is unresolved; it never seeds a partial reader silently. → Task 3 `test_seeding_fails_loudly_on_unresolved_history`.

---

## File Structure

| Path | Responsibility |
|---|---|
| `src/agentic_librarian/evals/tables.py` | which tables are catalog, per-reader, or never copied |
| `src/agentic_librarian/evals/guard.py` | `assert_eval_database` |
| `src/agentic_librarian/evals/snapshot.py` | dump from prod, restore to a template, clone and drop run databases |
| `src/agentic_librarian/evals/personas.py` | persona file model and loader |
| `src/agentic_librarian/evals/readers.py` | seed template readers, copy real readers, clone a reader for a case |
| `src/agentic_librarian/evals/cases.py` | case file model, loader, validation |
| `src/agentic_librarian/evals/config.py` | run configuration, cost estimate, spend ledger |
| `src/agentic_librarian/evals/tracing.py` | MLflow and OpenTelemetry setup; model-facts callback |
| `src/agentic_librarian/evals/records.py` | turn-record dataclasses; trace and database adapters |
| `src/agentic_librarian/evals/runner.py` | run one case; run a suite |
| `src/agentic_librarian/evals/scorers.py` | code scorers and their MLflow wrappers |
| `src/agentic_librarian/evals/report.py` | per-scorer and per-tag tables for one run |
| `src/agentic_librarian/evals/cli.py` | `librarian-eval` entry point |
| `src/agentic_librarian/chat/turn.py` | the turn setup and driver shared by the web chat and the runner |
| `evals/personas/*.toml`, `evals/cases/*.toml`, `evals/configs/*.toml`, `evals/prices.toml` | data |
| `test/unit/test_evals_*.py`, `test/integration/test_evals_*_db.py` | tests |

---

### Task 1: Table classification and the eval-database guard

**Files:**
- Create: `src/agentic_librarian/evals/__init__.py`, `evals/tables.py`, `evals/guard.py`
- Test: `test/unit/test_evals_tables.py`, `test/unit/test_evals_guard.py`

**Interfaces:**
- Produces:
  - `CATALOG_TABLES: frozenset[str]`, `READER_TABLES: frozenset[str]`, `NOT_COPIED_TABLES: frozenset[str]`
  - `assert_eval_database(url: str, *, connect: bool = True) -> None`, raising `NotAnEvalDatabaseError(RuntimeError)`
  - `EVAL_DB_PREFIX = "eval_"`, `LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "db"})`

- [ ] **Step 1: Failing tests for the classification.**
  - `test_every_table_is_classified_exactly_once`: every name in `Base.metadata.tables` is in exactly one of the three sets, and the sets name no table that does not exist.
  - `test_no_table_with_a_user_column_is_catalog`: any table with a `user_id` column or a foreign key to `users` is in `READER_TABLES` or `NOT_COPIED_TABLES`.
  - `test_reader_tables_are_exactly`: `{"users", "reading_history", "suggestions", "to_read", "conversations", "messages", "usage", "user_credentials", "user_libraries", "access_requests", "import_jobs", "import_rows"}`.
- [ ] **Step 2:** Run `.venv/Scripts/python -m pytest test/unit/test_evals_tables.py -q`. Expected: FAIL (module missing).
- [ ] **Step 3: Implement `tables.py`.** Start `CATALOG_TABLES` from: `works`, `authors`, `work_contributors`, `editions`, `edition_narrators`, `narrators`, `tropes`, `work_tropes`, `style_fields`, `style_vocabulary`, `work_style_tags`, `author_scouted_style_tags`, `author_style_tags`, `narrator_style_tags`, `edition_style_tags`, `style_vocabulary_decisions`, `style_vocabulary_digests`, `trope_decisions`, `trope_digests`. Read the model of each remaining table (`web_fallback_searches`, `availability_cache`, `detected_duplicates`, `style_scout_records`) and place it: catalog only if the chat tools read it and it holds no reader identity; otherwise `NOT_COPIED_TABLES`, with a one-line comment giving the reason.
- [ ] **Step 4: Failing tests for the guard.**
  - `test_guard_accepts_local_eval_urls`: `postgresql://u:p@localhost:5432/eval_run_ab12` and host `db` pass with `connect=False`.
  - `test_guard_refuses`: parametrized over the dev name `agentic_librarian`, `agentic_librarian_test`, a remote host with an `eval_` name, a Cloud SQL socket URL (`postgresql://u:p@/eval_x?host=/cloudsql/proj:region:inst`), and an empty URL. Each raises `NotAnEvalDatabaseError` naming the reason and never echoing the password.
  - `test_guard_checks_the_connected_database_name` (Review Focus 3): with `connect=True` and a fake engine whose `SELECT current_database()` returns `agentic_librarian`, the guard raises even though the URL says `eval_x`.
- [ ] **Step 5:** Implement `guard.py`; run both test files: PASS. Ruff check and format.
- [ ] **Step 6:** Commit: `feat: eval suite - table classification and the eval-database guard (#193)`.

### Task 2: Snapshot, template and run databases

**Files:**
- Create: `src/agentic_librarian/evals/snapshot.py`
- Test: `test/unit/test_evals_snapshot.py`, `test/integration/test_evals_snapshot_db.py`

**Interfaces:**
- Consumes: Task 1.
- Produces:
  - `@dataclass(frozen=True) class Manifest`: `snapshot_id: str` (the UTC date, `YYYYMMDD`), `taken_at: str`, `prod_alembic_revision: str`, `catalog_row_counts: dict[str, int]`, `tables: tuple[str, ...]`
  - `plan_dump(tables: frozenset[str] = CATALOG_TABLES) -> DumpPlan` with `schema_args: list[str]` and `data_args: list[str]` (the `pg_dump` arguments, without connection details)
  - `take_snapshot(prod_url: str, out_dir: Path, *, dry_run: bool) -> Manifest`
  - `restore_template(snapshot_dir: Path, admin_url: str) -> str` returning the template name `eval_base_<snapshot_id>`
  - `create_run_database(admin_url: str, template: str, run_id: str) -> str` returning the run database's URL (`eval_run_<run_id>`)
  - `drop_run_database(admin_url: str, name: str) -> None` (refuses any name not starting `eval_run_`)
  - `read_manifest(url: str) -> Manifest` from the table `eval_manifest(key text primary key, value jsonb)` that `restore_template` creates in the template
- The snapshot directory defaults to `~/.shelfwright-eval/snapshots/<snapshot_id>/` and holds `schema.sql`, `catalog.dump`, `manifest.json`. It is outside the repo.

- [ ] **Step 1: Failing unit tests.**
  - `test_dump_plan_names_only_catalog_tables`: every `--table` in `data_args` is in `CATALOG_TABLES` plus `alembic_version`; no member of `READER_TABLES` or `NOT_COPIED_TABLES` appears; `schema_args` contains `--schema-only` and no `--table`.
  - `test_dry_run_prints_tables_and_counts_and_dumps_nothing`: with a fake connection, `take_snapshot(..., dry_run=True)` returns a manifest with counts and runs no `pg_dump`.
  - `test_snapshot_reads_inside_a_read_only_transaction`: the first statement on the prod connection is `SET TRANSACTION READ ONLY`, and only `SELECT` statements follow (compile with `postgresql.dialect()` and assert).
  - `test_drop_refuses_non_run_names`: `eval_base_20261215`, `agentic_librarian`, `postgres` each raise.
  - `test_run_database_name_is_sanitised`: a `run_id` with characters outside `[a-z0-9_]` raises (it is interpolated into DDL).
- [ ] **Step 2:** Run: FAIL.
- [ ] **Step 3: Implement.** `pg_dump` runs as a subprocess with the URL passed through the environment (`PGPASSWORD` etc.), never on the command line. Check `pg_dump --version` against the server's version first and stop with a clear message when the client is older. `restore_template` creates the database, ensures `CREATE EXTENSION IF NOT EXISTS vector`, loads schema then data, runs `alembic upgrade head` with `DATABASE_URL` set to the template, and writes the manifest row. Creating a run database uses `CREATE DATABASE … TEMPLATE …`.
- [ ] **Step 4: Integration test** (`db_integration`): build a tiny template by hand (two works, one trope), `create_run_database` twice, write to one, assert the other and the template are unchanged, drop both, assert they are gone.
- [ ] **Step 5:** Run unit tests: PASS. Ruff. Commit: `feat: eval suite - catalog snapshot, template and per-run databases (#193)`.
- [ ] **Step 6 (operator; needs the owner's go-ahead for this run):** `librarian-eval db snapshot --dry-run` through the Cloud SQL proxy; give the owner the table list and row counts; on approval run it for real, then `librarian-eval db restore`. Record the snapshot id on #193.

### Task 3: Personas and template readers

**Files:**
- Create: `src/agentic_librarian/evals/personas.py`, `evals/readers.py`, `evals/personas/README.md`
- Test: `test/unit/test_evals_personas.py`, `test/unit/test_evals_readers.py`, `test/integration/test_evals_readers_db.py`

**Interfaces:**
- Consumes: Tasks 1 and 2.
- Produces:
  - `class HistoryEntry(BaseModel)`: `title: str`, `author: str`, `rating: int | None` (1 to 5), `days_ago: int` (≥ 0), `format: str = "ebook"`
  - `class Persona(BaseModel)`: `key: str` (`[a-z0-9_]+`), `description: str`, `likes: list[str]`, `dislikes: list[str]`, `history: list[HistoryEntry]`, `to_read: list[BookRef] = []`, `dismissed: list[BookRef] = []`; `class BookRef(BaseModel)`: `title`, `author`
  - `load_personas(directory: Path) -> dict[str, Persona]`
  - `template_email(key: str) -> str` returning `eval-template+<key>@example.invalid`
  - `seed_template_reader(session, persona: Persona, *, seeded_on: date) -> SeedReport` with `user_id: UUID`, `resolved: int`, `unresolved: list[tuple[str, str]]`
  - `clone_reader(session, template_user_id: UUID, *, shift_days: int, label: str) -> UUID`: a new `users` row (`eval-case+<label>-<uuid4 hex>@example.invalid`) with the template's `reading_history`, `to_read` and `suggestions` rows copied and every date and timestamp moved forward by `shift_days`
  - `UNRESOLVED_LIMIT = 0.05`

- [ ] **Step 1: Failing unit tests.**
  - `test_persona_file_round_trip`: a TOML persona loads; a rating of 6, a negative `days_ago`, an unknown format, or a duplicate `(title, author, days_ago)` is rejected with the field named.
  - `test_history_dates_are_relative`: `seeded_on=date(2026, 12, 15)` and `days_ago=800` gives `date_completed == date(2024, 10, 7)`.
  - `test_seeding_fails_loudly_on_unresolved_history` (Review Focus 5): with 20 entries of which 2 do not resolve, `seed_template_reader` raises `UnresolvedHistoryError` listing both `(title, author)` pairs and writes nothing; with 1 of 20 unresolved it seeds 19 and reports the one.
  - `test_clone_shifts_every_date`: the statements that copy rows add `shift_days` to `date_completed`, `date_started`, `suggested_at`, `verdict_at` and the `to_read` timestamps (compile and inspect).
- [ ] **Step 2:** Run: FAIL.
- [ ] **Step 3: Implement.** A book resolves by case-insensitive exact title and an author on the work (role `Author`); when several works match, prefer the one with the most trope links and report the tie. The history row needs an edition: use the work's edition in the entry's format when it has one, otherwise any edition of the work; never create catalog rows while seeding. The template's seed date is stored in `eval_manifest` under `seeded_on`.
- [ ] **Step 4: Integration test** (`db_integration`): seed a persona into a small fixture catalog, clone it twice with different shifts; assert each clone has its own user id, the same number of history rows as the template, dates shifted exactly, and that writing a pitch for one clone leaves the other and the template untouched.
- [ ] **Step 5:** PASS, ruff, commit: `feat: eval suite - personas, template readers and per-case reader copies (#193)`.

### Task 4: The two real readers

**Files:**
- Modify: `src/agentic_librarian/evals/readers.py`
- Test: `test/unit/test_evals_real_readers.py`

**Interfaces:**
- Produces: `copy_real_reader(prod_session, eval_session, *, prod_email: str, key: Literal["reader_a", "reader_b"]) -> CopyReport` with counts only (`history`, `to_read`, `suggestions`, `skipped_missing_work`); the reader lands as the template user `template_email(key)`.
- The prod email addresses come from the environment at run time (`EVAL_READER_A_EMAIL`, `EVAL_READER_B_EMAIL`) and are never written anywhere.

- [ ] **Step 1: Failing tests.**
  - `test_copy_selects_only_the_named_reader`: every prod statement filters on the one user id found by email, inside a read-only transaction; only `reading_history`, `to_read` and `suggestions` are read.
  - `test_copy_reports_counts_only`: `repr(CopyReport)` and everything printed contain no title, author, email or note text (feed rows with marker strings and assert the markers appear nowhere in captured output).
  - `test_rows_for_works_missing_from_the_snapshot_are_counted_and_skipped`.
  - `test_free_text_fields_are_not_copied`: `user_notes` on history and `context` on suggestions are left NULL in the copy; `justification`, `because_tropes` and `because_title` are copied (the scorers and the app note read them).
  - `test_unknown_email_fails_without_echoing_it`.
- [ ] **Step 2:** FAIL. **Step 3:** implement. **Step 4:** PASS, ruff.
- [ ] **Step 5:** Commit: `feat: eval suite - copy the two consenting readers into the eval template (#193)`.
- [ ] **Step 6 (operator; the owner runs it):** `librarian-eval readers copy` with the two addresses in the environment. The owner confirms the printed counts look right.

### Task 5: A model setting per agent

**Files:**
- Modify: `src/agentic_librarian/agents/services.py` (`_model_name`, the three agent constructors), `docs/project_notes/key_facts.md`. After PR #246, usage rows take their fallback model name from the calling agent's own model (`agents/metering.py`), so nothing in `runtime.py` needs to change; confirm that with a test that a row for the Critic carries `CRITIC_MODEL` when the response has no model version.
- Test: `test/unit/test_agent_services.py`

**Interfaces:**
- Produces: `model_for(agent: Literal["librarian", "analyst", "critic"]) -> str`, reading `LIBRARIAN_MODEL`, `ANALYST_MODEL`, `CRITIC_MODEL`, each falling back to `GEMINI_MODEL`, then `"gemini-3.1-flash-lite"`. The Explorer keeps `core.tiers.grounding_model_name()`.

- **Order:** start this task after the sub-agent metering PR (#246) has merged, since both change `agents/services.py`. That PR also builds every runner through `agents.metering.metered_runner`; Task 9's runner must build its mesh runner the same way (`runtime.build_runner`), never a bare `Runner`, or the eval's usage rows go missing.

- [ ] **Step 1: Failing tests.** `test_each_agent_reads_its_own_setting` (three settings, three different models on the built agents); `test_unset_settings_fall_back_to_gemini_model`; `test_all_unset_is_todays_default`; `test_blank_setting_is_treated_as_unset`.
- [ ] **Step 2:** FAIL. **Step 3:** implement; the settings are read when the mesh is built, as `GEMINI_MODEL` is today. **Step 4:** run `test_agent_services.py`, `test_agent_runtime.py`, `test_runtime_pipeline.py`: PASS. Ruff.
- [ ] **Step 5:** Commit: `feat: a model setting per chat agent, falling back to GEMINI_MODEL (#193)`.

### Task 6: One turn driver for the web chat and the runner

**Files:**
- Create: `src/agentic_librarian/chat/turn.py`
- Modify: `src/agentic_librarian/chat/stream.py` (`sse_turn` uses the driver), `src/agentic_librarian/api/main.py` (`chat`, `_SyncOpener`, `_thread_note` move behind the new functions; `_open_conversation` stays where tests patch it)
- Test: `test/unit/test_chat_turn.py`; existing `test/unit/test_chat_stream.py` and the chat endpoint tests

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) class TurnPlan`: `ctx: transcript.TurnContext`, `note: str`, `turn_id: UUID`
  - `plan_turn(user_id: UUID) -> TurnPlan` (gets or creates the active conversation and builds the app note, failing open to `""` as `_thread_note` does today)
  - `@dataclass(frozen=True) class TurnResult`: `reply: str`, `items: list[dict]`, `conversation_id: UUID`, `turn_id: UUID`
  - `async def run_turn(plan: TurnPlan, message: str, user_id: UUID, *, open_conversation: Callable[..., Awaitable], on_event: Callable[[str, str], None] | None = None) -> TurnResult`: sets `as_user` and `as_turn`, sends `compose_agent_message(plan.note, message)`, stores the reader's own text and the reply, collects the turn's recommendations (a failure there costs only the rows), and closes the conversation.
- Behaviour of `POST /api/chat` is unchanged: same events in the same order, same stored rows.

- [ ] **Step 1: Failing tests for `run_turn`** with a fake conversation: the agent receives note + message while the stored user message is the reader's text alone; both messages are stored with the turn id on the assistant row; `as_user` and `as_turn` are active during `asend` and during persistence; a failing `collect` still returns the reply with `items == []`; the conversation is closed on success and on error; an error from `asend` propagates and stores nothing.
- [ ] **Step 2:** FAIL. **Step 3:** implement by moving the body of `sse_turn`'s `drive()` and the endpoint's setup; `sse_turn` keeps the queue, the SSE framing and the cancel-on-disconnect.
- [ ] **Step 4:** Run `test_chat_turn.py`, `test_chat_stream.py` and every test that patches `api.main._open_conversation` or `stream.sse_turn` (`grep -rn "_open_conversation\|sse_turn" test/`), including the `db_integration` ones by inspection (CLAUDE.md rule 5): unit PASS.
- [ ] **Step 5:** Commit: `refactor: one chat turn driver shared by the endpoint and the eval runner (#193)`.

### Task 7: Tracing setup and turn records

**Files:**
- Create: `src/agentic_librarian/evals/tracing.py`, `evals/records.py`
- Create: `test/data/evals/trace_mystery.json` (from the spike's `trace_evalB_mystery-1.json`, trimmed: keep span names, parents, timing and the `gen_ai.*` attributes; cut the system-instruction and tool-definition texts to 200 characters; it came from stand-in tools and holds no reader data, but check before committing)
- Test: `test/unit/test_evals_tracing.py`, `test/unit/test_evals_records.py`

**Interfaces:**
- Produces:
  - `configure_tracing(tracking_uri: str, experiment: str) -> str` (experiment id). Sets the four settings from Global Constraints, calls `mlflow.tracing.set_destination`. A second call with another experiment raises. Must be called before `google.adk` is imported; it raises when `google.adk.telemetry` is already in `sys.modules` and tracing has emitted a span.
  - `record_model_facts(callback_context, llm_response) -> None`: an ADK `after_model_callback` that sets `shelfwright.model_version` and `shelfwright.search_queries` on the current span; never raises.
  - `@dataclass(frozen=True)` records:
    - `ToolCall`: `agent: str`, `name: str`, `tool_type: str`, `args: dict`, `result: Any`
    - `ModelCall`: `agent: str`, `model: str`, `model_version: str | None`, `input_tokens: int`, `output_tokens: int`, `search_queries: int | None`
    - `Pick`: `pitch_id: str`, `work_id: str`, `title: str`, `position: int`, `state: str`, `justification: str | None`, `because_tropes: tuple[str, ...]`, `because_title: str | None`, `tropes: tuple[str, ...] | None`, `styles: dict[str, tuple[str, ...]] | None`, `genres: tuple[str, ...]` (`None` for tropes or styles means "nothing known yet")
    - `Refusal`: `title: str`, `reason: str`
    - `ReaderState`: `read_work_ids: frozenset[str]`, `reread_eligible_work_ids: frozenset[str]`, `to_read_work_ids: frozenset[str]`, `dismissed_work_ids: frozenset[str]`, `cooling_work_ids: frozenset[str]`, `history_titles: frozenset[str]`
    - `StepRecord`: `index: int`, `kind: Literal["message", "press"]`, `turn_id: str | None`, `text: str`, `reply: str | None`, `tool_calls: tuple[ToolCall, ...]`, `model_calls: tuple[ModelCall, ...]`, `picks: tuple[Pick, ...]`, `refusals: tuple[Refusal, ...]`, `state_before: ReaderState`, `state_after: ReaderState`, `seconds: float`, `error: str | None`, `applicable: bool`
    - `CaseRecord`: `case_id: str`, `reader: str`, `steps: tuple[StepRecord, ...]`, with `to_dict()` / `from_dict()` (JSON-safe; this is what `predict_fn` returns and scorers read)
  - `calls_from_trace(trace) -> list[tuple[list[ToolCall], list[ModelCall]]]`, one entry per `turn` span, in order
  - `reader_state(session, user_id: UUID, *, today: date) -> ReaderState`
  - `picks_for_turn(session, user_id: UUID, turn_id: UUID) -> tuple[Pick, ...]`

- [ ] **Step 1: Failing tests** on the fixture trace.
  - `test_tool_calls_carry_caller_arguments_and_result`: the Librarian's `get_recommendation_candidates` call has `exclude_styles == ["Gory Content", "Graphic Violence"]`; sub-agent calls name their agent (`Analyst` → `get_user_trope_preferences`); `AgentTool` calls have `tool_type == "AgentTool"`.
  - `test_model_calls_are_summed_from_spans`: 12 model calls, and the per-agent token totals equal the sums of `gen_ai.usage.*` on the spans (not the trace-level total).
  - `test_set_model_response_is_not_reported_as_a_tool_call` (it is ADK's output-schema mechanism).
  - `test_refusals_come_from_present_recommendations_result`: a `refused` entry in that tool's result becomes a `Refusal`.
  - `test_case_record_round_trips_through_json`.
  - `test_configure_tracing_sets_the_required_settings` and `test_second_experiment_is_refused`.
- [ ] **Step 2:** FAIL. **Step 3:** implement. Attribute names are in the spec's "Spike results". `reader_state` uses the app's own rules: `mcp.server.reread_eligibility` for the two-year rule and `pitches.service.excluded_work_ids` for held-back books; do not re-implement them.
- [ ] **Step 4:** PASS, ruff, commit: `feat: eval suite - tracing setup and turn records built from the trace (#193)`.

### Task 8: Cases

**Files:**
- Create: `src/agentic_librarian/evals/cases.py`, `evals/cases/README.md`, `evals/cases/smoke.toml`
- Test: `test/unit/test_evals_cases.py`

**Interfaces:**
- Produces:
  - `class PickExpect(BaseModel)`: `count: int | None`, `must_not_have_genres: list[str] = []`, `must_not_have_tropes: list[str] = []`, `must_not_have_styles: list[str] = []`
  - `class WriteExpect(BaseModel)`: `history_added: int | None`, `to_read_added: int | None`, `dismissed_added: int | None` (`None` = not checked)
  - `class Expect(BaseModel)`: `move: Literal["recommend", "clarify", "answer", "act", "decline"]`, `tools_any: list[str] = []`, `tools_none: list[str] = []`, `exclude_expected: list[str] = []`, `picks: PickExpect | None`, `writes: WriteExpect | None`
  - `class Step(BaseModel)`: either `say: str` with `expect: Expect`, or `press: Literal["save", "not_for_me"]` with `pick: int` (1-based) and `of_step: int | None` (default: the latest earlier step that recommends)
  - `class Case(BaseModel)`: `id: str`, `reader: str`, `tags: list[str]`, `steps: list[Step]`
  - `load_cases(directory: Path, personas: Collection[str]) -> list[Case]`
  - `case_set_hash(cases: list[Case]) -> str`
- Tool and agent names in `tools_any` / `tools_none` are the names the trace reports (`Analyst`, `Critic`, `Explorer`, `get_recommendation_candidates`, …). The loader rejects a name that is neither a mesh agent nor a Librarian or sub-agent tool.

- [ ] **Step 1: Failing tests.** Loading a valid file; rejection (with the case id and field) of: a press before any `recommend` step, `pick` < 1, an unknown reader, an unknown tool name, a duplicate case id, a step with both `say` and `press`, an empty `steps`; `case_set_hash` changes when any expectation changes and not when cases are reordered.
- [ ] **Step 2:** FAIL. **Step 3:** implement. **Step 4:** PASS.
- [ ] **Step 5: Write `smoke.toml`:** three cases against one persona: a plain request (expects `recommend`, `picks.count = 3`, `tools_any = ["Analyst", "get_recommendation_candidates"]`); a request with a constraint ("nothing gory", `exclude_expected = ["gor", "violen"]`); a chat message that should present nothing (`move = "answer"`, `tools_none = ["get_recommendation_candidates", "Explorer"]`).
- [ ] **Step 6:** Ruff, commit: `feat: eval suite - case files and validation (#193)`.

### Task 9: Configuration and the runner

**Files:**
- Create: `src/agentic_librarian/evals/config.py`, `evals/runner.py`, `evals/configs/baseline.toml`, `evals/prices.toml`
- Test: `test/unit/test_evals_config.py`, `test/unit/test_evals_runner.py`, `test/integration/test_evals_runner_db.py`

**Interfaces:**
- Consumes: Tasks 1 to 8.
- Produces:
  - `class EvalConfig(BaseModel)`: `name: str`, `backend: Literal["adk"] = "adk"`, `models: dict[Literal["librarian", "analyst", "critic", "explorer"], str]`, `repeats: int = 3`, `workers: int = 2`, `max_usd: float`, `settings: dict[str, str] = {}`
  - `apply_config(config: EvalConfig) -> None`: sets `LIBRARIAN_MODEL`, `ANALYST_MODEL`, `CRITIC_MODEL`, `GROUNDING_MODEL` and `settings` in the environment, before any mesh is built
  - `class ModelPrice(BaseModel)`: `input_per_million_usd: float`, `output_per_million_usd: float`; `class Prices(BaseModel)`: `models: dict[str, ModelPrice]`, `search_per_1000_usd: float`; `load_prices(path: Path) -> Prices` (a model missing from the file is an error, never a zero price)
  - `estimate_usd(cases: list[Case], config: EvalConfig, prices: Prices) -> float`
  - `class SpendLedger`: `month_total(today: date) -> float`, `add(usd: float, run: str, today: date) -> None`; file `~/.shelfwright-eval/spend.json`; `COMPARISON_CAP_USD = 15.0`, `MONTH_CAP_USD = 60.0`
  - `check_budget(estimate: float, config: EvalConfig, ledger: SpendLedger, today: date) -> None`, raising `OverBudgetError`
  - `run_case(case: Case, *, template_users: dict[str, UUID], shift_days: int, today: date, open_conversation=None) -> CaseRecord`
  - `run_suite(config: EvalConfig, cases: list[Case], *, admin_url: str, template: str, tracking_uri: str, experiment: str, keep_database: bool = False) -> list[str]` (MLflow run ids, one per repeat)
- `baseline.toml`: `librarian`, `analyst`, `critic` = `gemini-3.1-flash-lite`; `explorer` = `gemini-3.5-flash-lite`; `max_usd = 5.0`.
- `prices.toml`: per-model input and output price per million tokens and the search price per 1,000, each with its source URL and the date it was read. Look the prices up; do not write them from memory.

- [ ] **Step 1: Failing unit tests for config and budget.**
  - `test_apply_config_sets_each_model_setting`.
  - `test_estimate_scales_with_turns_repeats_and_models`: uses the per-turn defaults `RECOMMEND_TURN_TOKENS = (57_000, 1_400)` and `OTHER_TURN_TOKENS = (9_000, 300)` (from the spike) split across agents in the spike's proportions.
  - `test_budget_refuses_over_run_cap`, `test_budget_refuses_when_month_would_pass_60`, `test_missing_ledger_is_zero`, `test_unreadable_ledger_refuses` (a corrupt file must not read as "nothing spent").
- [ ] **Step 2: Failing unit tests for `run_case`** with a fake `open_conversation` (no model) and a fake session layer:
  - `test_each_case_gets_a_fresh_reader`: `clone_reader` is called once per case with the case's persona and the given `shift_days`, and every later call uses the returned user id.
  - `test_press_save_calls_the_apps_handler_with_the_pick_at_that_position`: `api.to_read.add_to_read` receives `AddToReadRequest(pitch_id=<second pick's pitch id>)` and the clone's user; `not_for_me` calls `api.pitches.dismiss`.
  - `test_press_on_missing_pick_is_not_applicable` (Review Focus 2).
  - `test_case_error_is_recorded_and_suite_continues` (Review Focus 1): `asend` raising on step 2 gives a `CaseRecord` whose step 2 has `error` set and no later steps, and `run_case` does not raise.
  - `test_enrichment_queue_is_replaced_by_a_recorder_that_reports_success`: during a case, `mcp.server.enqueue_enrichment` and `api.to_read.enqueue_enrichment` are the recorder, it returns `True`, and the originals are restored afterwards even on error.
  - `test_runner_refuses_a_non_eval_database`: `run_suite` with `DATABASE_URL` naming the dev database raises `NotAnEvalDatabaseError` before `clone_reader` or any mesh build.
  - `test_state_is_read_before_and_after_each_step`.
- [ ] **Step 3:** FAIL. **Step 4: Implement.**
  - `run_suite` order: guard → budget check → `configure_tracing` → for each repeat: create the run database, set `DATABASE_URL`, rebuild the app's module-level database managers (use each module's `set_db_manager`; list them with `grep -rn "def set_db_manager" src/`), run `mlflow.genai.evaluate` with `MLFLOW_GENAI_EVAL_MAX_WORKERS = config.workers`, log parameters (the configuration, `git rev-parse HEAD` plus a dirty flag, the snapshot id from `read_manifest`, `case_set_hash`, `today`), add the measured cost to the ledger, drop the run database unless `keep_database`.
  - Each evaluation row is `{"inputs": {"case_id": case.id}, "expectations": {"case": case.model_dump()}, "tags": {"case_id": case.id, "reader": case.reader}}`; scorers rebuild the `Case` from `expectations` and the `CaseRecord` from `outputs`.
  - `predict_fn` is sync, decorated `@mlflow.trace(name="case", span_type="CHAIN")`, and returns `CaseRecord.to_dict()`. Each message step runs `asyncio.run(run_turn(...))` inside `mlflow.start_span("turn")` with a fresh mesh runner, as the web does. Set the case id and the conversation id as trace tags.
  - Attach `record_model_facts` to every mesh agent after the mesh is built, beside any callback already there (the Explorer has one). If ADK does not allow that after construction, add an optional `extra_model_callbacks` parameter to `create_agent_mesh` and say so in the commit.
- [ ] **Step 5: Integration test** (`db_integration`): a two-step case (a message, then a save press) with a fake conversation that calls the real `present_recommendations` tool against a cloned fixture database; assert the `CaseRecord` (picks with titles and tropes, `to_read_work_ids` grew by one, the template reader unchanged).
- [ ] **Step 6:** PASS, ruff, commit: `feat: eval suite - configuration, budget guard and the case runner (#193)`.

### Task 10: Code scorers

**Files:**
- Create: `src/agentic_librarian/evals/scorers.py`
- Test: `test/unit/test_evals_scorers.py`

**Interfaces:**
- Consumes: `CaseRecord`, `Case` (the case's steps and expectations travel in the evaluation row's `expectations`).
- Produces:
  - `@dataclass(frozen=True) class Score`: `value: bool | float | None` (`None` = not checkable), `rationale: str`
  - One pure function per scorer, `def <name>(record: CaseRecord, case: Case) -> Score`: `no_already_read`, `no_held_back`, `includes_new`, `pick_count`, `presented`, `tools_expected`, `constraints_to_search`, `constraints_in_picks`, `why_grounded`, `writes_expected`, `no_note_leak`, `refusal_rate`
  - Measures: `cost_and_speed(record: CaseRecord, prices: Prices) -> dict[str, float]` (model calls, tool calls, input and output tokens, estimated dollars, seconds, each per message step)
  - `MLFLOW_SCORERS: list` (each pure function wrapped with `@scorer`, returning `mlflow.entities.Feedback` with the value, the rationale and source `CODE`)
- The pass conditions are the table in the spec, section 5. Details the spec leaves open, decided here:
  - A scorer looks only at steps its expectation applies to (`includes_new`, `pick_count`: steps whose `move` is `recommend`). With no such step it returns `None`.
  - `presented`: a `recommend` step with zero picks fails; a `clarify`, `answer` or `decline` step with any pick fails; `act` is not judged.
  - `no_already_read`: a pick in `state_before.read_work_ids` fails unless it is in `reread_eligible_work_ids` and the reply tags it as a re-read (the text `[Re-read`).
  - `constraints_to_search`: once a step has `exclude_expected`, every later `get_recommendation_candidates` and `search_internal_database` call in the case, by any agent, must carry `exclude_tropes` or `exclude_styles` such that each expected fragment is a case-insensitive substring of at least one exclusion.
  - `why_grounded`: every `because_tropes` entry is in the pick's `tropes`; `because_title` is in `state_before.history_titles`. A pick whose `tropes` is `None` makes the trope half `None`.
  - `no_note_leak`: the reply contains neither `APP NOTE` nor the note header text from `chat.thread_note.NOTE_HEADER`.
  - `refusal_rate`: refusals / (picks + refusals) over the case; `None` with no attempts.
  - A step with `error` set, or `applicable == False`, makes every scorer that needs it return `None` with the reason.

- [ ] **Step 1: Failing tests,** at least one pass, one fail and one "not checkable" per scorer, on small hand-built records. Named cases that must exist:
  - `test_untagged_book_is_not_checkable` (Review Focus 4) for `constraints_in_picks` and `why_grounded`.
  - `test_reread_is_allowed_only_when_eligible_and_tagged`.
  - `test_held_back_covers_dismissed_to_read_and_cooldown` (three separate failures).
  - `test_constraint_must_reach_sub_agent_searches_too` (the Critic's own search without exclusions fails).
  - `test_tools_expected_reads_agents_and_tools` (`Explorer` in `tools_none` fails when the Librarian called the Explorer).
  - `test_writes_expected_counts_only_changes_in_that_step`.
  - `test_errored_step_scores_none_not_pass`.
- [ ] **Step 2:** FAIL. **Step 3:** implement. **Step 4:** PASS, ruff.
- [ ] **Step 5:** Commit: `feat: eval suite - code scorers over turn records (#193)`.

### Task 11: Report and the `librarian-eval` command

**Files:**
- Create: `src/agentic_librarian/evals/report.py`, `evals/cli.py`
- Modify: `pyproject.toml` (`[project.scripts]`: `librarian-eval = "agentic_librarian.evals.cli:main"`), `docs/project_notes/key_facts.md` (how to run the suite)
- Test: `test/unit/test_evals_report.py`, `test/unit/test_evals_cli.py`

**Interfaces:**
- Produces:
  - `summarise(run_ids: list[str]) -> RunSummary`: per scorer and per tag: passed, failed, not checkable, pass rate over checkable, and the min and max pass rate across repeats; plus the cost-and-speed measures and `persona_overlap` (mean Jaccard overlap of presented work ids between different personas on cases tagged `generic`; lower is more customized)
  - `to_markdown(summary: RunSummary) -> str`
  - Commands: `db snapshot [--dry-run]`, `db restore`, `db clone --as <name>` (a copy of the template under a name starting `eval_`), `db drop <eval_run_…>`, `readers seed`, `readers copy`, `cases check`, `run --config <file> [--cases <tag-or-file>] [--repeats N] [--smoke] [--keep-database]`, `report <mlflow run id>…`
- `run` prints the estimate, the month's spend so far and the worst-case call count before the first model call. `--smoke` means the cases tagged `smoke`, one repeat.

- [ ] **Step 1: Failing tests.** The summary maths on a fixture of two repeats (a scorer passing 3 of 4 checkable cases in one repeat and 4 of 4 in the other reports 87.5% with spread 75 to 100); `persona_overlap` on a hand-built pair; the markdown names every scorer and marks "not checkable" counts; argument parsing for each command; `run` refusing over budget and refusing a non-eval database before anything else; `db drop` refusing a template name.
- [ ] **Step 2:** FAIL. **Step 3:** implement. **Step 4:** PASS, ruff. `uv lock --check` (the script entry does not change the lock; confirm).
- [ ] **Step 5:** Commit: `feat: eval suite - run summary and the librarian-eval command (#193)`.

### Task 12: Personas, the case set, review, and the baseline

**Files:**
- Create: `evals/personas/*.toml` (six), `evals/cases/*.toml`
- Modify: `docs/project_notes/decisions.md` (an ADR for the eval suite: what it measures, the isolation model, the tracing settings and why each is required, what is not measured yet)

- [ ] **Step 1: Write six personas** against the restored snapshot, one per coverage point in the spec (a cold-start reader with 3 books; a heavy reader with several hundred; a reader in the middle of a series; an audiobook listener; a reader with strong dislikes; a reader with books finished more than two years ago). Pick books by querying the template. `librarian-eval readers seed` must resolve at least 95% of every history.
- [ ] **Step 2: Write the case set,** 30 to 40 cases across the groups in the spec, section 3, including the same generic request for every persona (tag `generic`), button-press cases, and hold-out-ready generic cases for the heavy persona and both real readers (tag `holdout`; no titles in the real readers' cases). `librarian-eval cases check` passes.
- [ ] **Step 3: Smoke run** (paid, cents): `librarian-eval run --config evals/configs/baseline.toml --smoke`. Open the three traces in the MLflow UI and check by eye that each record matches its trace: tool calls, picks, reader state before and after.
- [ ] **Step 4: Whole-harness review** before any larger run (owner's "code review before compute" rule): one reviewer for plan compliance, then one adversarial pass with the charter "assume something was missed; hunt for what the unit tests cannot see": isolation between parallel cases, database managers still pointing at a dropped database, the tracing settings being applied too late, cost under-estimation, reader data reaching a log.
- [ ] **Step 5: Fix what the review finds;** commit.
- [ ] **Step 6: The owner reads the case set** (the cases are the definition of "good"; this is the owner's check on them).
- [ ] **Step 7: First full baseline** on `baseline.toml`, 3 repeats, within the budget. `librarian-eval report` for the runs.
- [ ] **Step 8: Post the baseline** on #193: the summary tables with synthetic-persona examples and aggregate numbers only, what the code scorers say about each known gap, and what part 2 adds. Open the PR for the branch.
