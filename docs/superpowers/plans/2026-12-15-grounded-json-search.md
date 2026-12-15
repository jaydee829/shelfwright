# Grounded Scouts: Enforced JSON Schema with Search — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Grounded scouts ask Gemini for an enforced JSON schema with Google Search. A paid trial measures this against today's prompt-JSON first. Then it is rolled out to `DirectKnowledgeScout`, `LLMTropeScout` and web_identify's extraction step.

**Architecture:** One new provider method, `generate_json`, on the grounded-LLM providers in `scouts/grounded_llm.py`:
- it builds `response_mime_type="application/json"` + `response_json_schema` from a pydantic model, with the `google_search` tool when grounded;
- it validates the answer against the model;
- it returns the parsed object together with the search record.

An operator trial script compares three prompt variants on real catalog rows. Scouts then switch to `generate_json`; the variant is the one the owner picks after the trial.

**Tech Stack:** Python 3.11, google-genai 2.34 (locked), pydantic v2, pytest.

**Spec:** `docs/superpowers/specs/2026-12-15-grounded-json-search-design.md`

## Global Constraints

- **Model:** the pinned grounding model stays `gemini-3.5-flash-lite` (`core/tiers.DEFAULT_GROUNDING_MODEL`). No model change.
- **ADK Explorer:** untouched; it stays on prompt-JSON.
- **Discriminators:** untouched; their research/decide split (ADR-080) is a later step.
- **Metering and logging:** every Gemini call still goes through `_record_gemini_usage` (the requested name is recorded in usage) and, when grounded, `_log_grounded_search`.
- **Claude backend** (`AGENT_BACKEND=claude`): it keeps working. `ClaudeGroundedLLM.generate_json` uses its existing prompt-JSON path and validates with the same pydantic model.
- **No new dependencies.**
- **Testing:** memory is low on the host, so run focused tests only. CI is the full-suite gate (owner standing rule).
- **Trial:** runs read-only against prod, only via the operator helper. It is owner-approved for about 90 calls (about 150-250 searches) once. Rerunning needs a new approval.

## Review Focus

1. **The API rejects schema + google_search on this model** (HTTP 400). Expected: `generate_json` raises a clear `SchemaUnsupportedError` naming the model. The trial reports it, and scouts are not switched. → Task 1 test `test_generate_json_surfaces_schema_rejection`.
2. **A schema-valid answer with no search record** where the caller requires evidence. Expected: the answer is marked `searched=False`. `DirectKnowledgeScout` then returns `{}`, not memory facts. → Task 3 test `test_audiobook_answer_without_search_is_not_used`.
3. **Empty or blocked response** (no text part). Expected: `generate_json` returns `StructuredAnswer(data=None, ...)`, and the scout returns `{}`, never crashing. → Task 1 test `test_generate_json_empty_response_is_none`.
4. **A model answer that fails schema validation** (for example a `relevance_score` of `"high"`). Expected: one retry, then `data=None`. No exception reaches ScoutManager. → Task 1 test `test_generate_json_invalid_then_valid_retries_once`.
5. **Callers on the Claude backend.** Expected: `generate_json` exists on `ClaudeGroundedLLM` and validates; `searched` is `None` (unknown). → Task 1 test `test_claude_generate_json_validates_and_reports_unknown_search`.

---

### Task 1: `generate_json` on the grounded-LLM providers

**Files:**
- Modify: `src/agentic_librarian/scouts/grounded_llm.py` (add `StructuredAnswer`, `SchemaUnsupportedError`, `GeminiGroundedLLM.generate_json`, `ClaudeGroundedLLM.generate_json`; extend the `GroundedLLM` protocol)
- Test: `test/unit/test_grounded_llm.py`

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) class StructuredAnswer(Generic[T])`, with fields:
    - `data: T | None`
    - `searched: bool | None` (True when `search_queries` is non-empty; None when the provider can't report)
    - `search_queries: tuple[str, ...] | None`
    - `source_uris: tuple[str, ...] | None`
    - `grounding_record: str | None`
    - `raw_text: str`
  - `class SchemaUnsupportedError(RuntimeError)`
  - `GroundedLLM.generate_json(self, prompt: str, schema: type[BaseModel], grounded: bool = True, caller: str = "grounded_llm.generate_json") -> StructuredAnswer`
- `caller` is the value logged in `grounded_search` / `gemini_model_rerouted`, so each scout is countable separately.

- [ ] **Step 1: Write failing tests.** Use a fake `_client.models.generate_content` that records its `config`, as the existing tests in this file do.
  - `test_generate_json_sends_schema_and_search_tool`: `config["response_mime_type"] == "application/json"`; `config["response_json_schema"] == Schema.model_json_schema()`; `config["tools"] == [{"google_search": {}}]` when grounded, and `[]` when `grounded=False`.
  - `test_generate_json_returns_validated_model_and_search_record`: response text `{"narrators":["Ray Porter"],"audio_minutes":970}` with grounding queries `("project hail mary audiobook",)` → `data == Schema(...)`, `searched is True`, `search_queries == ("project hail mary audiobook",)`.
  - `test_generate_json_no_search_record_is_searched_false`: grounding metadata absent → `searched is False`.
  - `test_generate_json_invalid_then_valid_retries_once`: the first text fails validation and the second is valid → exactly 2 calls; `data` valid. Both calls are metered (`record_llm_call` called twice with the requested model name).
  - `test_generate_json_empty_response_is_none`: no text twice → `data is None`, no exception.
  - `test_generate_json_surfaces_schema_rejection`: the fake raises `genai.errors.ClientError` with code 400 → `SchemaUnsupportedError` whose message contains the model name.
  - `test_generate_json_logs_grounded_search_with_caller`: the stdout `grounded_search` line has `caller == "x.y"` (passed as `caller=`).
  - `test_claude_generate_json_validates_and_reports_unknown_search`: `ClaudeGroundedLLM` with `_agenerate` patched to return valid JSON text → `data` validated, `searched is None`.
- [ ] **Step 2:** Run `.venv/Scripts/python -m pytest test/unit/test_grounded_llm.py -q`. Expected: the new tests FAIL (AttributeError: generate_json).
- [ ] **Step 3: Implement.**
  - Gemini: `config={"response_mime_type": "application/json", "response_json_schema": schema.model_json_schema(), "tools": ...}`.
  - Validate with `schema.model_validate_json(json_payload(text))`, reusing `core.llm_json.json_payload` to tolerate fences.
  - Retry once on `ValidationError` or empty text.
  - Map a 400 `ClientError` to `SchemaUnsupportedError`.
  - Reuse `_extract_grounding` and `_grounding_record` for the record.
  - Claude: call `generate(prompt + JSON-shape hint from schema, grounded)`, validate, `searched=None`.
- [ ] **Step 4:** Run the same command. Expected: all PASS. Run `uvx ruff check` and `uvx ruff format` on both files.
- [ ] **Step 5:** Commit: `feat: grounded LLM generate_json - enforced JSON schema with the search record (#193)`.

### Task 2: Trial script and the paid trial (decision gate)

**Files:**
- Create: `scripts/grounded_json_trial.py` (operator-run, `live`; the repo keeps operator trials in `scripts/`, like `style_trial.py`)
- Test: `test/unit/test_grounded_json_trial.py` (selection and summary maths only; no network)

**Interfaces:**
- Consumes: `GeminiGroundedLLM.generate_json`, `StructuredAnswer` (Task 1); the selection approach of the 2026-12-14 scratch trial (`audiobook_source_trial.py`): read-only, `SET TRANSACTION READ ONLY`, connection closed before any model call.
- Produces: a JSON report plus a printed summary per variant. The schemas `AudiobookFacts` and `TropeList` are defined here first and moved to `scouts/schemas.py` in Task 3:
  - `AudiobookFacts`: `title: str | None`, `narrators: list[str]`, `audio_minutes: int | None`
  - `TropeList`: `tropes: list[TropeItem]`
  - `TropeItem`: `trope_name: str`, `description: str`, `relevance_score: float` (`Field(ge=0, le=1)`), `justification: str`

- [ ] **Step 1:** Write failing tests:
  - `test_selection_sql_is_read_only_and_column_explicit`: compile the selection with `postgresql.dialect()` and assert there is no `INSERT`, `UPDATE` or `DELETE`, and `SET TRANSACTION READ ONLY` is issued first.
  - `test_summary_counts_per_variant`: fake results for 3 variants → `searched_rate`, `json_valid_rate`, `narrator_agreement` and `mean_searches` as expected.
- [ ] **Step 2:** Run them. Expected: FAIL.
- [ ] **Step 3:** Implement `scripts/grounded_json_trial.py`. Flags: `--editions 20 --works 10 --seed 193 --out <path> --dry-run`.
  - **Variants:**
    - `prompt_json`: today's `DirectKnowledgeScout` and `LLMTropeScout` prompts, sent with `generate`;
    - `schema_search`: the same task text without the JSON-format lines, sent with `generate_json`;
    - `schema_exact_search`: `schema_search` with a first line naming the query to run: `"First run this exact Google search: \"{title} {author} audiobook narrator length\""` for audiobooks, and `"\"{title} {author} tropes themes\""` for tropes.
  - **Agreement:**
    - narrators: compared with stored `edition_narrators` and the Hardcover answer, using the `person_key` verdicts from the 2026-12-14 script;
    - length: within ±3% / ±10%;
    - tropes: overlap with the stored approved tropes of the work, by name after `standardize_trope` normalisation.
  - `record_llm_call` is replaced in memory, so no usage rows are written.
- [ ] **Step 4:** Run the tests: PASS. Run ruff. Commit: `feat: grounded JSON trial script (#193)`.
- [ ] **Step 5 (operator, controller):** `--dry-run` first, then the real run via `prod_run.sh --gemini`. Post the summary table on #193.
- [ ] **Step 6 (gate):** The owner picks the variant: `schema_search` or `schema_exact_search`, or "neither" (stop and keep the two-call fallback from the spec). Record the choice in the plan's checkbox notes. Tasks 3-5 use the chosen variant's prompt shape.

### Task 3: `DirectKnowledgeScout` on `generate_json`

**Files:**
- Create: `src/agentic_librarian/scouts/schemas.py` (move `AudiobookFacts`, `TropeList`, `TropeItem` here; the trial script imports from here)
- Modify: `src/agentic_librarian/scouts/metadata_scout.py` (`DirectKnowledgeScout.scout_audiobook`, ~line 716)
- Test: `test/unit/test_metadata_scout.py`

**Interfaces:**
- Consumes: `generate_json`, `StructuredAnswer`, `AudiobookFacts`.
- Produces: the same return contract as today: `{"title", "narrator_names", "audio_minutes"}` or `{}`. `narrator_source` stays `"model"` (ADR-090).

- [ ] **Step 1:** Failing tests, with a fake `GroundedLLM` injected via `llm=`:
  - `test_audiobook_uses_schema_with_search`: the fake records `schema is AudiobookFacts`, `grounded is True`, and `caller == "metadata_scout.direct_knowledge"`.
  - `test_audiobook_answer_without_search_is_not_used`: `searched=False` → returns `{}`.
  - `test_audiobook_unknown_search_is_used`: `searched=None` (Claude) → facts returned, as today.
  - `test_audiobook_maps_fields`: returns `narrator_names == ["Ray Porter"]` and `audio_minutes == 970`.
  - `test_audiobook_schema_unsupported_falls_back_to_prompt_json`: `generate_json` raises `SchemaUnsupportedError` → the old `generate` + `_safe_extract_json` path runs once, and the result is still subject to the search rule (`generate_with_grounding` gives the record).
- [ ] **Step 2:** Run: FAIL.
- [ ] **Step 3:** Implement with the Task 2 winner's prompt shape.
- [ ] **Step 4:** Run the tests in `test_metadata_scout.py`, `test_narrator_sources.py` and `test_hardcover_narrators.py`: PASS. Run ruff.
- [ ] **Step 5:** Commit: `feat: audiobook scout uses an enforced schema with search; memory-only answers are not used (#193)`.

### Task 4: `LLMTropeScout` on `generate_json`

**Files:**
- Modify: `src/agentic_librarian/scouts/metadata_scout.py` (`LLMTropeScout.search`, ~line 749)
- Test: `test/unit/test_trope_scout.py`

**Interfaces:**
- Consumes: `generate_json`, `TropeList`.
- Produces: the same contract as today, `{"tropes": [...]}` or `{}` (GH #98: empty is falsy). Tropes do not require a search. Well-known books are fine from memory, and the trial decides nothing different unless it shows otherwise. The search record is still logged.

- [ ] **Step 1:** Failing tests:
  - `test_tropes_use_schema`: `schema is TropeList`, `caller == "metadata_scout.tropes"`.
  - `test_tropes_out_of_range_score_is_rejected_by_schema`: covered by Task 1's retry → `{}`.
  - `test_tropes_empty_list_is_falsy`.
  - `test_tropes_returned_as_dicts`: downstream persist expects dicts with `trope_name`, `description`, `relevance_score` and `justification`.
- [ ] **Step 2:** Run: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run `test_trope_scout.py` plus the persist trope tests (`grep -l LLMTropeScout test/unit`): PASS. Run ruff.
- [ ] **Step 5:** Commit: `feat: trope scout uses an enforced schema (#193)`.

### Task 5: web_identify extraction on an enforced schema, plus docs

**Files:**
- Modify: `src/agentic_librarian/scouts/web_identify.py` (`GeminiWebSearch.extract` ~line 501; its JSON fields from `extraction_prompt` ~line 232 become a pydantic `WebRecord` in `scouts/schemas.py`)
- Modify: `docs/project_notes/decisions.md` (new ADR: enforced schema + search for the grounded scouts, the trial numbers and the owner's variant choice; a dated note under ADR-080 saying the collapse of the two-call split is next), `docs/project_notes/issues.md`
- Test: `test/unit/test_web_identify.py`

**Interfaces:**
- Consumes: `generate_json(grounded=False)`.
- Produces: `extract()` still returns the JSON text that its callers parse. Keep the callers unchanged by returning `answer.data.model_dump_json()`, or `""` when `data is None`.

- [ ] **Step 1:** Failing tests:
  - `test_extract_sends_schema_without_tools`;
  - `test_extract_invalid_answer_returns_empty_string`.
- [ ] **Step 2:** Run: FAIL.
- [ ] **Step 3:** Implement. Write the ADR and the issues entry.
- [ ] **Step 4:** Run `test_web_identify.py` and `test_web_fallback.py`: PASS. Run ruff.
- [ ] **Step 5:** Commit: `feat: web identification extracts with an enforced schema; ADR for schema + search (#193)`. Open the PR. The body includes the trial table, the expected change in search volume (from the trial's mean searches per call × deep-pass volume) and "full suite: CI is the gate (low memory, owner standing rule)".
