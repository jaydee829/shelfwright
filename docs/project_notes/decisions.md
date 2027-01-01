# Architectural Decision Records

This file documents key architectural decisions, their context, and trade-offs.

## Templates

### ADR-XXX: Decision Title (YYYY-MM-DD)

**Context:**
- Why the decision was needed
- What problem it solves

**Decision:**
- What was chosen

**Alternatives Considered:**
- Option 1 -> Why rejected
- Option 2 -> Why rejected

**Consequences:**
- Benefits
- Trade-offs

## Decisions

### ADR-001: Model Context Protocol (MCP) for Data Access (2026-01-27)
**Context:**
- Need a standardized way to expose database and internal utilities to specialized agents.
**Decision:**
- Adopt Model Context Protocol (MCP) as the communication layer for data tools.
**Consequences:**
- Pros: Seamless integration with MCP-compliant agents, unified tool interface.

### ADR-002: A2A Protocol for Agent Collaboration (2026-01-27)
**Context:**
- Need robust multi-agent coordination for search, filtering, and ranking.
**Decision:**
- Use the A2A Protocol (Linux Foundation standard).
**Consequences:**
- Pros: Standardized discovery, secure messaging, structured delegation.

### ADR-003: Postgres + pgvector for Storage (2026-01-27)
**Context:**
- Need to store both relational metadata and semantic embeddings (tropes, styles).
**Decision:**
- PostgreSQL with `pgvector` extension.
**Consequences:**
- Pros: Single database for relational and vector data, solid ecosystem.

### ADR-004: MLOps Stack Selection (2026-01-27)
**Context:**
- Need orchestration, versioning, and experiment tracking.
**Decision:**
- Dagster (Orchestration), DVC (Data Versioning), MLFlow (Experiment Tracking).
**Consequences:**
- Pros: Industry-standard tools for reproducibility and monitoring.

### ADR-005: Standardized Testing Strategy (2026-01-28)
**Context:**
- Need to ensure all agents and contributors follow consistent testing practices (TDD, coverage, use-case driven).
**Decision:**
- Adopt a formal testing strategy documented in `docs/testing_strategy.md`, enforced via agent protocols and a standardized `.agent/workflows/test.md` workflow.
**Consequences:**
- Pros: Higher code quality, better maintainability, consistent verification across different agents.
- Cons: Slightly higher initial overhead for new contributors.
### ADR-006: Secure Credential Management & Interactive Prompting (2026-01-28)
**Context:**
- Need to prevent hardcoded credentials and ensure users are prompted for missing information in interactive environments.
**Decision:**
- Use `python-dotenv` for local configuration.
- Implement interactive prompting for missing `POSTGRES_USER` and `POSTGRES_PASSWORD` in `DatabaseManager`.
- Raise `ValueError` if credentials remain missing in non-interactive environments.
**Consequences:**
- Pros: Enhanced security by removing fallbacks, improved user experience in local development.

### ADR-007: Local-Only Service Exposure for Development (2026-01-28)
**Context:**
- Need to minimize the attack surface of Docker services during local development.
**Decision:**
- Bind Postgres and MLFlow ports to `127.0.0.1` in `docker-compose.yml`.
**Consequences:**
- Pros: Services are not exposed to the local network by default.
- Cons: Requires manual reconfiguration for remote access or container-to-container access from outside the default bridge network.

### ADR-008: Data Versioning Scope (2026-01-30)
**Context:**
- Misconfiguration was found where orchestration code was tracked by DVC instead of Git.
**Decision:**
- DVC MUST only be used for data files (e.g., `data/raw/*.csv`).
- Orchestration code and other Python source files MUST be tracked exclusively by Git.
**Consequences:**
- Pros: standard dev ergonomics, better code reviews, avoidance of "missing file" errors during local development.

### ADR-009: Encapsulate Ingest Logic in HistoryIngestor (2026-01-30)
**Context:**
- CSV cleaning and model mapping were becoming scattered and harder to test in isolation.
**Decision:**
- Create a `HistoryIngestor` class to centralize cleaning (via `cleaning.py`) and SQLAlchemy object generation (`to_models`).
**Consequences:**
- Pros: Cleaner Dagster assets, easier unit testing of the ingest pipeline, clear path for Phase 2 enrichment.

### ADR-010: Contextual Year Inference for Ambiguous Dates (2026-01-30)
**Context:**
- The raw CSV contains ambiguous dates like "4-Jan" without a year.
- These dates appear in clusters that share a year with unambiguous dates (e.g., "1/7/2020").
**Decision:**
- Use contextual inference (`ffill` and `bfill`) on extracted years from unambiguous dates within the same CSV to fill missing years.
**Consequences:**
- Pros: Automated reconstruction of historical dates without manual data entry.
- Cons: **Dependency on Row Order**. If the CSV rows are not chronologically clustered, the inferred year may be incorrect. Downstream logic must be aware that `date_completed` may be an estimate in these cases.
### ADR-011: Dual-Pathway Audiobook Scouting & MLFlow Benchmarking (2026-01-30)
**Context:**
- Audiobook metadata (especially duration) is often inconsistent across sources.
- Comparison between "web scraping + parsing" vs "direct LLM knowledge" is needed to determine the most reliable and cost-effective method.
**Decision:**
- Implement two concurrent scouting pathways:
    - **Pathway A (Scraping)**: Google Custom Search -> BeautifulSoup Scraping -> LLM Extraction.
    - **Pathway B (Direct)**: Gemini Model with built-in Search Grounding.
- Log both results, latency, and success metrics to MLFlow for benchmarking.
**Consequences:**
- Pros: Data-driven decision making for metadata sources, fallback robustness.
- Cons: Increased API cost during the experimentation phase.

### ADR-012: Trope Deduplication via Semantic Similarity (2026-02-06)
**Context:**
- Book scouts often return inconsistent tags (e.g., "Enemies-to-Lovers" vs "Enemies to Lovers").
- We need a way to group these into standardized tropes to avoid sparse vector space and fragmented recommendations.
**Decision:**
- Use `text-embedding-004` (Gemini) for trope vectorization.
- Implement a `TropeManager` that checks for exact name matches first, then uses cosine similarity with a default threshold of `0.85` to deduplicate incoming tags.
**Consequences:**
- Pros: Automated standardization, reduces noise in the database, improves recommendation relevance.
- Cons: Small risk of false positives (merging distinct tropes) if the threshold is too low.

### ADR-013: Hybrid Data Access and Coarse-Grained MCP Tools (2026-02-06)
**Context:**
- Need to balance performance for batch ingestion (Flow 1) with agentic flexibility for recommendations (Flow 2).
- Pure MCP for batch ingestion introduces significant overhead and complex transaction management.
**Decision:**
- **Flow 1 (ETL)**: Use direct SQLAlchemy/ORM access for deterministic, high-performance batch processing.
- **Flow 2 (Agents)**: Use Model Context Protocol (MCP) for agent discovery and interaction.
- **Tool Design**: Implement "Coarse-Grained" MCP tools that encapsulate complex logic (e.g., search + filter + pgvector math) into single atomic operations.
**Consequences:**
- Pros: High performance for data pipelines, reduced latency/cost for agents, robust ACID compliance for complex recommendation transactions.
- Cons: Duplicate logic definitions (SQLAlchemy models vs MCP schemas), though minimized by sharing core internal scouts/managers.

### ADR-014: Standardized Use of Single With Statements (2026-02-06)
**Context:**
- Nested `with` statements (e.g., `with A: with B:`) are less readable and trigger linting errors (SIM117).
- Consistency across the codebase is required to satisfy pre-commit checks.
**Decision:**
- Always use a single `with` statement with multiple contexts separated by commas (e.g., `with A, B:`).
- This applies to database sessions, file handles, and mock patches.
**Consequences:**
- Pros: Cleaner code, guaranteed compliance with `ruff` (SIM117), reduced indentation levels.

### ADR-016: Explicit Session Flushing for Dependency Management (2026-02-06)
**Context:**
- In complex transactions, new entities are often created and immediately used as foreign keys for subsequent records (e.g., creating a Work and then checking for its Edition).
- SQLAlchemy does not populate the `id` field of a new object until the session is flushed to the database.
**Decision:**
- Explicitly call `session.flush()` after adding a new entity if its ID is required for a subsequent query or relationship within the same transaction.
**Consequences:**
- Pros: Prevents "ID is None" race conditions and data integrity issues.
- Cons: Minor performance overhead of an extra database round-trip (though usually negligible compared to the risk of data corruption).

### ADR-017: Abstract Scout Architecture (2026-02-06)
**Context:**
- As we add more metadata sources (OpenLibrary, StoryGraph, etc.), the monolithic `MultiSourceScout` and loose functions become difficult to maintain and test.
- Need a standardized way to define new sources with consistent error handling and initialization.
**Decision:**
- Adopt a hierarchical abstract architecture:
    - `BaseScout` (ABC): Core contract and shared utilities.
    - `APIScout`: Specialized for structured REST/GraphQL APIs.
    - `LLMScout`: Specialized for unstructured/semantic data using LLMs.
- All metadata sources MUST be implemented as classes inheriting from this hierarchy.
- **ScoutManager**: A central coordinator will handle the registration and merging of multiple scouts.
**Consequences:**
- Pros: Highly modular, easy to add/remove sources, standardized error handling, better testability via class mocking.
- Cons: Slightly more boilerplate for simple APIs.

### ADR-015: Prohibition of Broad Except-Pass Blocks (2026-02-06)
**Context:**
- The use of `except Exception: pass` (or broad `except: pass`) swallows all errors, including keyboard interrupts and unexpected logic failures, making debugging difficult.
**Decision:**
- Broad `except-pass` blocks are strictly prohibited.
- Error handling must be specific (e.g., `except ValueError`) or log the error before continuing.
- When using libraries that provide safety flags (like `errors="coerce"` in Pandas), rely on those instead of broad try-except blocks.
**Consequences:**
- Pros: Better error visibility, easier debugging, more robust code.
- Cons: Requires more explicit handling of edge cases.

### ADR-018: Dual-Verification Pattern for Environment-Dependent Logic (2026-02-06)
**Context:**
- Development occurs in varied environments (Local Windows without Docker vs Docker-ready containers).
- Database-dependent logic (vector search, complex SQL) is difficult to verify without a live instance.
**Decision:**
- Adopt a **Dual-Verification Pattern** for all database-dependent components:
    1.  **Mock Verification**: Use unit tests with mocks to verify code logic and flow. These must run in all CI environments.
    2.  **Live Verification**: Use `@pytest.mark.db_integration` tests to verify actual SQL and data behavior. These run only when a database is reachable.
- Both test types must be implemented simultaneously to ensure parity.
**Consequences:**
- Pros: Guaranteed logic verification in CI, robust data verification in staging/local-docker, clear documentation of environmental dependencies.
- Cons: Increased testing overhead (writing tests twice).

### ADR-019: 4-Agent Specialist Mesh (2026-02-13)
**Context:**
- Monolithic agents are difficult to tune and suffer from "prompt bloat."
- Need to separate "Strategic Planning" from "Data Scouting" and "Nuanced Ranking."
**Decision:**
- Adopt a 4-agent cognitive mesh:
    1. **Librarian**: Orchestrator (Delegation).
    2. **Analyst**: Strategist (Parameter extraction).
    3. **Explorer**: Scout (External discovery).
    4. **Critic**: Matchmaker (Ranking & Feedback).
**Consequences:**
- Pros: Specialized tuning for each agent, modular reasoning, easier to debug failure points.

### ADR-020: Google AI Agent SDK for Mesh Communication (2026-02-13)
**Context:**
- Need a standardized protocol for discovery and delegation between agents.
- The project is already in the Google/Gemini ecosystem.
**Decision:**
- Use the **Google AI Agent SDK** (implements the A2A protocol) to power the agent services.
**Consequences:**
- Pros: Native A2A support, seamless Gemini integration, scalable to Vertex AI Agent Engine.

### ADR-021: Association Object for Contributor Roles (2026-02-17)
**Context:**
- Need to support multiple roles per work (e.g., Author, Editor, Translator) which a simple junction table or direct relationship cannot handle well.
**Decision:**
- Refactor `work_contributors` into a full association object `WorkContributor` with a `role` field.
**Consequences:**
- Pros: Robust support for anthologies and translated works.
- Cons: Slightly more complex queries (extra join).

### ADR-022: Relational Style Model & Vectorization (2026-02-17)
**Context:**
- Literary and performance styles (pacing, tone, voice diff) were stored in `JSONB` blobs, making them difficult to deduplicate or use for vector similarity.
**Decision:**
- Create a standardized `Style` model with embeddings.
- Link Authors, Narrators, and Works to this model via association tables (`AuthorStyle`, `NarratorStyle`, `WorkStyle`).
**Consequences:**
- Pros: Semantic deduplication via `StyleManager`, enabling high-precision vector-based recommendations.

### ADR-023: Informed Scouting (Contextual baseline) (2026-02-17)
**Context:**
- Scouting a book's style without knowing the author's general profile leads to redundant or inconsistent "deltas."
**Decision:**
- Pass the existing Author's styles from the database into the LLM prompt as a "baseline."
- Instruct the LLM to only report stylistic deviations (deltas) from this baseline for the specific work.
**Consequences:**
- Pros: Cleaner work-specific metadata, higher accuracy in identifying "stylistic drift."

### ADR-024: Style Inheritance & Override Pattern (2026-02-17)
**Context:**
- Most books by an author share their core style, but some vary (e.g., Running Man vs The Stand).
**Decision:**
- Implement an inheritance pattern in MCP tools (`get_work_details`):
    1. Retrieve `WorkStyle` overrides first.
    2. Inherit missing attributes from the primary `AuthorStyle` profile.
**Consequences:**
- Pros: Most granular data is always used; avoids massive data duplication.

### ADR-025: Strict Import Hierarchy (2026-02-17)
**Context:**
- Circular dependencies were common between Models, Scouts, and Assets.
**Decision:**
- Move most just-in-time (JIT) imports to the top level to establish a clear hierarchy (Models -> Managers -> Scouts -> Assets).
- Use service layers or manual `sys.path` injection only where absolutely necessary to maintain tool alignment.
**Consequences:**
- Pros: Better IDE support, predictable load order.
- Cons: Requires careful management of model dependencies.

### ADR-026: Temporal Re-read Decay Logic (2026-02-17)
**Context:**
- Need to allow recommendations of previously read books without spamming the user with recent reads.
**Decision:**
- Implement a 2.0-year "decay" threshold. Books read >2 years ago are marked as `is_re_read_candidate`.
**Consequences:**
- Pros: Surfaces beloved classics while maintaining discovery of new titles.

### ADR-027: Hybrid Trope-Style Semantic Search (2026-02-17)
**Context:**
- Recommendations based on tropes alone are too plot-focused; styles alone are too vibe-focused.
**Decision:**
- Combine Trope and Style vector similarity into a single discovery tool (`search_internal_database`).
- Average vectors within categories and merge candidate sets.
**Consequences:**
- Pros: Recommendations that match both the "what" (plot) and "how" (prose/tone) of user taste.

### ADR-028: Tiered Feedback (Mood vs. Preference) (2026-02-17)
**Context:**
- User mood ("not in the mood for violence") shouldn't permanently block tropes or books.
**Decision:**
- Handle "Moods" as transient session constraints passed to the Critic for rank penalties.
- Handle "Preferences" (Already Read, Dismissed) as persistent database status updates.
**Consequences:**
- Pros: Responsive to immediate state without losing long-term accuracy.

### ADR-029: Trope-RAG Justification (2026-02-17)
**Context:**
- Users need to know *why* a book was suggested to build trust in the agent.
**Decision:**
- Retrieve trope names, general descriptions, and book-specific "justification" evidence from the DB.
- Force the Critic agent to anchor its reasoning in these specific facts.
**Consequences:**
- Pros: Transparent, grounded, and evidence-based recommendations.

### ADR-030: Lazy Initialization for Global Service Managers (2026-02-17)
**Context:**
- Instantiating global managers (like `DatabaseManager`) at the module level caused crashes during test collection in environments without full configuration (CI).
**Decision:**
- Use lazy initialization for all heavy service managers. Defer credential validation and resource allocation until the first actual use.
- Add override hooks (`set_db_manager`) to allow test-time dependency injection.
**Consequences:**
- Pros: Safe imports across all environments, improved testability.
- Cons: Slightly more complex internal state management.

### ADR-031: Composite Primary Keys for Style Link Tables (2026-02-18)
**Context:**
- An author or work can have multiple style attributes (e.g., 'pacing' and 'tone') associated with the same `style_id` or different ones.
- The previous schema `(author_id, style_id)` as the primary key prevented linking the same style to different attributes for the same entity.
**Decision:**
- Include `attribute_type` in the primary key for `AuthorStyle`, `NarratorStyle`, and `WorkStyle`.
- The new composite primary key is `(entity_id, style_id, attribute_type)`.
**Consequences:**
- Pros: Enables rich, multi-dimensional style tagging; aligns with the `WorkContributor` pattern.
- Cons: Requires database migration for existing installations.

### ADR-032: SQL-Level Vector Similarity with pgvector (2026-02-18)
**Context:**
- Calculating cosine similarity in-memory by loading all tropes or styles is a performance bottleneck as the database grows.
**Decision:**
- Use `pgvector`'s `cosine_distance` operator directly in SQLAlchemy queries (`.order_by(Style.embedding.cosine_distance(vec))`).
- Implement an `lru_cache` for embedding generation to reduce API costs and latency.
**Consequences:**
- Pros: Significant performance gains (uses database indexing), lower memory usage, reduced API costs.
- Cons: Tightens dependency on `pgvector` functionality.

### ADR-033: Eager Loading to Prevent N+1 Queries in Agent Tools (2026-02-18)
**Context:**
- MCP tools like `get_unacted_suggestions` were performing recursive queries for work metadata, tropes, and styles within loops.
**Decision:**
- Use SQLAlchemy `joinedload` and `selectinload` to eagerly fetch all required relationships in a single optimized query.
**Consequences:**
- Pros: Massive reduction in database round-trips; improved response time for the Librarian agent.
- Cons: Slightly more complex query definitions.

### ADR-034: Isolated Database for `db_integration` Tests (2026-05-30)
**Status:** Accepted and implemented (2026-05-30) in `test/conftest.py` — a dedicated `*_test` database is auto-created and all tables are truncated before each `db_integration` test.

**Context:**
- The `db_integration` suite had never been executed before the stack ran under Docker on a single machine. Once it ran, several isolation problems surfaced:
  - Tests run against the **same** database the application uses (`POSTGRES_DB=agentic_librarian`), so they pollute real data.
  - There is **no cleanup** between tests, so rows accumulate across runs. This caused non-deterministic passes (e.g. `search_internal_database` returned results from a *previous* test's committed rows rather than the current test's seed).
  - The MCP tools intentionally open their own independent sessions and commit (coarse-grained design, ADR-013), so a single outer transaction cannot wrap a test for rollback — the tools' commits escape it.

**Decision:**
- Run `db_integration` tests against a **dedicated test database** (e.g. `agentic_librarian_test` via a `TEST_POSTGRES_DB` / `DATABASE_URL` override), never the application database.
- Reset state with a **function-scoped autouse fixture that truncates all tables** before each `db_integration` test (the session-scoped fixture from the schema-creation work continues to create the schema + `vector` extension once).

**Alternatives Considered:**
- Per-test transactional rollback (bind the session to a SAVEPOINT) → rejected: the MCP tools open new sessions on the engine and commit, so their writes bypass and survive the test's transaction.
- `drop_all` + `create_all` per test → rejected: slower than `TRUNCATE`, and still unsafe against the app DB without a separate database.
- Status quo (shared DB, commit seed before tool calls — the stopgap applied in commit 43ed411) → insufficient: it makes the current assertions pass but leaves data pollution and run-to-run drift.

**Consequences:**
- Pros: Deterministic, repeatable integration tests; no risk to application/dev data; aligns with the Dual-Verification mandate (ADR-018).
- Cons: Requires provisioning a separate database in local/compose/CI environments and a truncation fixture; marginally more setup per test run.

### ADR-035: Internal (DB) vs External (Web) Search Clarification & Phased Mesh Delivery (2026-05-30)
**Context:**
- The spec and `agents/search_strategies.py` used "Internal" (Mode A) and "External" (Mode B) to mean *where the web search runs* — in-process `google-genai` grounding vs a separate A2A microservice. **Both are web search.** This conflicts with the intuitive meaning ("internal" = our database) and caused real confusion.
- The 4-agent mesh does not actually run yet: no `model` is set on the `LlmAgent`s, there is no ADK Runner/session entrypoint, and the Explorer has no search capability. Phase 3 was marked COMPLETED but only the *components* exist; they are not wired to run.

**Decision:**
- **Adopt functional naming.** *Internal = retrieval from our Postgres DB* (existing/read/suggested books — already wired via the Critic's `search_internal_database` and the Librarian's `get_unacted_suggestions` / `get_user_trope_preferences`). *External = web discovery via search grounding* (finding new/unread books — the Explorer's job, currently the gap).
- The earlier "Mode A (in-process grounding) vs Mode B (external A2A service)" distinction is an **implementation detail of External web discovery**, not a functional split. The MVP uses Mode A (in-process Gemini grounding); the external A2A service (Mode B) is deferred.
- **Deliver the runnable mesh as four phased specs** (each its own spec → plan → implementation), order 1 → (2, 3) → 4:
    1. **Mesh runtime foundation** — set models on all agents (via `GEMINI_MODEL`), build the ADK Runner/session + a `run_recommendation(prompt)` entrypoint so the Librarian executes and delegates.
    2. **Explorer = external web discovery** — grounded web search on the Explorer; verify real new-book discovery ("ENV-015 part 2").
    3. **Internal retrieval readiness** — DB-backed tools (preferences, vector search, history) return real results against a seeded DB (needs a real Flow 1 enrichment run); rename internal/external in code + docs.
    4. **End-to-end recommendation + Trope-RAG** — full Librarian→Analyst→Explorer→Critic chain yields a justified, logged recommendation; e2e test.

**Consequences:**
- Clearer architecture and naming; removes the Internal/External ambiguity.
- ENV-015 part 2 is scoped to Spec 2 (Explorer external discovery).
- `search_strategies.py`'s A/B benchmark is decoupled from the live mesh (kept as an experiment or removed later).
- Phase 3's "COMPLETED" status was component-level, not runnable-mesh-level; these four specs close that gap.

### ADR-036: The Librarian is a Multi-Turn Conversational Agent (2026-05-30)
**Context:**
- The Librarian should feel like talking to a librarian who remembers the exchange and knows the user's reading history (use_cases.md Levels 4–6: follow-ups, "I already read that" corrections, social signals). A single prompt→response call is too restrictive, and responses may legitimately be a list of authors, authors + an example book, or specific titles depending on the request.

**Decision:**
- The recommendation runtime hosts the Librarian in an ADK `Runner` with a **reusable session**. The public abstraction is a multi-turn `LibrarianConversation` (`start_conversation` → `send` → `send` …) that reuses one `(user_id, session_id)` so the agent remembers prior turns. `run_recommendation(prompt)` remains a one-shot convenience over the same path.
- **Two layers of memory:** *within-conversation memory* = the ADK session; *durable "knows everything you've read"* = the Postgres reading-history DB via the agents' tools, independent of any conversation.
- **Response shape** (authors, authors + an example book, or specific books) is Librarian instruction/behavior decided per request — not constrained by the runtime.
- Spec 1 uses `InMemorySessionService` (ephemeral conversations); `DatabaseSessionService` (Postgres, resumable conversations across restarts) is a deferred upgrade.

**Consequences:**
- Supports the Level 4–6 conversational use cases within a session; the durable user profile persists in the DB regardless of session lifetime.
- Conversations are not resumable across app restarts until `DatabaseSessionService` is adopted.
- Realized by ADR-035 Spec 1; design at `docs/superpowers/specs/2026-05-30-mesh-runtime-foundation-design.md`.

### ADR-037: Pin ADK at 2.1.0 for the Mesh; Defer Upgrade (2026-05-31)
**Context:**
- Spec 2 needs grounded web search on the Explorer, which is a *sub-agent*. ADK forbids built-in tools in sub-agents, but `GoogleSearchTool(bypass_multi_tools_limit=True)` converts the built-in search into a function-calling tool that is allowed there.
- A live spike on the **installed ADK 2.1.0** verified this works — both standalone and via Librarian→Explorer (`AgentTool`) — returning real recent (2024) titles. Note: `use_interactions_api` (the newer documented form) is **not** a real parameter in 2.1.0 (it is silently ignored); `bypass_multi_tools_limit` works on its own.

**Decision:**
- Keep `google-adk` pinned at **2.1.0** for now. Implement the Explorer's grounded search with `GoogleSearchTool(bypass_multi_tools_limit=True)` (no Interactions API).
- Do **not** upgrade ADK mid-feature: the Spec 1 mesh runtime (`Runner`, `LlmAgent`, sessions, `AgentTool`) is built and verified against 2.1.0, and ADK is fast-moving with pinned siblings (`a2a-sdk`, `google-genai`).

**Consequences:**
- Pros: minimal, spike-verified path; no risk to the just-merged Spec 1 runtime.
- **Tech debt (deferred):** a benign `[EXPERIMENTAL] JSON_SCHEMA_FOR_FUNC_DECL` warning; we forgo newer native multi-tool / Interactions-API ergonomics and easy grounding-citation surfacing. **An ADK upgrade is its own future task** — do it when a newer capability is actually needed (e.g. grounding citations for Spec 4), with a full re-verification of the mesh.

**Update (2026-05-31, during Spec 4 brainstorming):** Investigated whether to upgrade ADK for `output_schema`+tools. Findings: **2.1.0 is already the latest stable** on PyPI (line: 2.1.0 › 1.34.1 › …; nothing newer to upgrade to short of unreleased git `main`). The capabilities we thought we lacked actually shipped *below* 2.1.0 and are present: **`output_schema` together with tools** (improvements in 1.26.0, 2026-02-26) and **grounding/citation metadata + interactions-API** (1.27.0, 2026-03-12). Empirically verified in the container: `LlmAgent(tools=[...], output_schema=...)` constructs cleanly and the LlmAgent source states *"The ADK supports using output_schema and tools together … enforcing structure only on the reply."* So the earlier "forgo output_schema" framing was based on stale general docs, not our installed version. **Decision:** stay on 2.1.0, **use `output_schema`+tools natively** (Spec 4), and raise the dependency floor to `google-adk>=2.1.0` / `google-genai>=1.72` so a fresh resolve keeps the capability. The `bypass_multi_tools_limit` approach for `google_search` in a *sub-agent* remains correct (a separate built-in-tools-in-sub-agents constraint). Grounding-citation surfacing is available if a later spec wants it — no upgrade required.

### ADR-038: Security Review is a Per-Spec Practice (2026-05-31)
**Context:**
- The system is an agentic mesh with live web grounding (Spec 2) and a mutable database. The two classic exposures are SQL injection (DB) and prompt injection (LLM mesh acting on untrusted web text). A PR #20 review prompted making security review a standing practice rather than ad hoc.
- Current posture audited: SQLi is mitigated by construction (SQLAlchemy ORM, parameterized queries, no raw/`text()` SQL); crash-on-bad-input was the class closed by the `get_work_details` UUID guard.

**Decision:**
- Run a lightweight threat-model checklist (untrusted inputs, trust boundaries, tool input validation, write authorization, secret handling) during **each spec's review**, and log findings in `docs/project_notes/security.md`.
- Logged two open findings now: **SEC-001** (prompt injection via the Explorer's web grounding) and **SEC-002** (write-tool authorization). Both are slated for **Spec 4**, where the full write-path mesh comes together.

**Consequences:**
- Pros: security gets a recurring, low-overhead review without front-loading a heavy security spec or slipping the recommendation MVP; findings are tracked, not lost.
- Cons: concrete hardening of SEC-001/002 is deferred to Spec 4 — acceptable given the single-user, bounded blast radius today.

### ADR-039: Remove the Orphaned `search_strategies.py` Experiment; Functional Naming is Canonical (2026-05-31)
**Context:**
- `agents/search_strategies.py` defined `InternalSearchAgent` (Mode A: in-process genai
  grounding) and `ExternalA2AAgent` (Mode B: simulated A2A) — both *web* search in the old,
  confusing sense flagged by ADR-035. It was a standalone MLflow experiment with no
  production importer, used the quota-dead `gemini-2.0-flash`, and was superseded by the
  Spec 2 Explorer (grounded `GoogleSearchTool`).

**Decision:**
- Remove the module and its unit test. Functional naming is canonical: **internal =
  retrieval from our Postgres DB** (`search_internal_database`, `get_user_trope_preferences`,
  `get_unacted_suggestions`, `check_reading_history`); **external = web discovery** (the
  Explorer). `agents/services.py` already conforms — no rename needed there.

**Consequences:**
- Less dead code and one fewer source of the internal/external ambiguity. The deferred
  in-process-vs-A2A (Mode A/B) comparison, if ever revisited, is an implementation detail of
  external discovery (ADR-035), not a functional split.

### ADR-040: One-Shot Recommendation is a Fixed-Order SequentialAgent Pipeline (2026-05-31)
**Context:**
- The fully LLM-driven Librarian orchestration was non-deterministic (REC-016): one-shot calls
  sometimes asked a clarifying question instead of answering, and delegation runs sometimes ended
  on a tool/transfer event yielding "(no response)". Web discoveries (no DB id) could not be ranked
  by the Critic.

**Decision:**
- `run_recommendation` runs a fixed-order ADK `SequentialAgent` pipeline (Analyst →
  InternalCandidates → Explorer → Enrichment → Critic → Logger) and returns
  `state["recommendation"]`. The sequence is code, not an LLM decision, so ordering is deterministic
  and the final text is read from session state (not the last event). The conversational multi-turn
  Librarian (ADR-036) is unchanged for interactive chat.
- Web discoveries are de-duped + enriched + persisted (`enrich_and_persist_work` + the shared
  `persist_enriched_work`) so the Critic ranks them with DB-backed Trope-RAG.

**ADK 2.1.0 mechanics (verified empirically during implementation):**
- `output_schema` works together with **function** tools, so the **Analyst** uses `output_schema=Targets`.
  But the **Explorer's `google_search` is a built-in tool**, and Gemini rejects combining a built-in tool
  with function-calling (which is how `output_schema` is enforced) — so the Explorer has NO `output_schema`;
  it emits a JSON `{"books":[...]}` object as text, parsed by the pipeline's Enrichment step.
- Custom (non-LLM) pipeline steps write state via `Event(actions=EventActions(state_delta={...}))`; direct
  `ctx.session.state` mutation does NOT persist in 2.1.0.
- `SequentialAgent` logs a benign deprecation warning (the `Workflow` replacement is not shipped in 2.1.0);
  it remains the correct API for our pinned version.

**Consequences:**
- Deterministic, testable one-shot recommendations; discoveries become first-class catalog Works.
- Security hardening (SEC-001/002) is deferred to Spec 5 but structured for: discoveries are consumed as
  data and all writes funnel through MCP tools (`enrich_and_persist_work` is the single new write surface).
- The live end-to-end test (`test_recommendation_e2e.py`) is `api_dependent`; live verification is gated on
  Gemini quota (free-tier). Each pipeline piece is independently covered by deterministic offline tests.

### ADR-041: Pluggable Agent Backend (ADK + Claude Agent SDK) (2026-06-01)
**Context:**
- The ADK mesh calls models via API keys (Gemini), which cannot reach the user's Claude Max
  *subscription* quota — only the Claude Agent SDK's auto-detected Claude Code auth can. The Gemini
  free-tier 429 wall repeatedly blocked live verification.

**Decision:**
- Introduce a `RecommendationBackend` Strategy seam at the `run_recommendation` entrypoint
  (`AGENT_BACKEND=adk|claude`, default `adk`). `ADKBackend` wraps the existing SequentialAgent pipeline
  verbatim; `ClaudeBackend` is explicit Python sequencing of Claude Agent SDK `query()` calls (Analyst →
  internal candidates → Explorer-with-web-search → enrich → Critic → log), exposing the SAME in-process MCP
  tools via `create_sdk_mcp_server`. Prompts (`agents/prompts.py`), schemas (`agents/schemas.py`), and pure
  helpers (`agents/candidates.py`) are shared so the two backends never drift; the shared Explorer prompt was
  made tool-agnostic ("use your web search tool") so it reads correctly for both google_search (ADK) and
  WebSearch (Claude).
- Structured agent output on the Claude backend uses **JSON-as-text parsed by `coerce_schema_value`** (the
  SDK's `output_format` semantics were undocumented at v0.2.87; the text approach is the robust fallback).
- Embeddings stay on Gemini (pgvector / `gemini-embedding-001`) for both backends — separate, low-volume
  quota. `claude-agent-sdk` is an optional extra; the `claude` CLI is installed in the devcontainer and
  authenticated in-container (one-time manual login) for Max-quota calls.

**Consequences:**
- The recurring Gemini quota wall is bypassable by flipping one config value; the ADK work is preserved as
  the default backend. Two agent implementations to maintain. Using subscription quota for a personal app is
  a ToS gray area (acceptable for personal use; not a supported product path). Conversational Librarian on
  Claude and security hardening (SEC-001/002) remain out of scope.
- Live validation of the Claude backend is deferred until the `claude` CLI is authenticated; the
  `allowed_tools` web-search identifier ("WebSearch" vs "web_search") must be verified on the first live run
  (issues.md REC-019). Each non-LLM piece is covered by deterministic offline tests.

### ADR-042: Model Routing (grounding vs non-grounding) + Transient-Error Retry (2026-06-01)
**Context:**
- The first live e2e run crashed on an uncaught `503 UNAVAILABLE` ("model experiencing high demand") from
  `gemini-2.5-flash` — Google appears to be squeezing gemini-2.5 free-tier capacity. gemini-3.1-flash-lite is
  stable with markedly higher free-tier throughput, but is below 3 Flash on quality and free-tier Search
  *grounding* on the 3.x family is currently unreliable/ambiguous. Two distinct needs (grounded discovery vs
  plain generation) were sharing one model config (`GEMINI_MODEL`), so they couldn't be routed separately.

**Decision:**
- Split model config into two roles. `GEMINI_MODEL` (default **gemini-3.1-flash-lite**) drives the
  NON-grounding mesh agents (Analyst, Critic, Librarian) — high throughput, off the squeezed 2.5 capacity.
  New `GROUNDING_MODEL` (default **gemini-2.5-flash**, honouring `EXPLORER_MODEL` as a back-compat alias)
  drives everything that uses Gemini Search grounding: the Explorer agent AND the LLM scouts
  (StyleScout/LLMTropeScout/audiobook), which were previously (incorrectly) pinned to `GEMINI_MODEL`.
- Add a single shared `HttpRetryOptions` (`llm_retry.py`: 5 attempts, exp backoff, codes 429/500/502/503/504)
  applied everywhere Gemini is called: ADK agents via `Gemini(model=..., retry_options=...)`, and the scout /
  embedding `genai.Client(http_options=...)`. This rides through transient demand spikes instead of crashing
  the run (resolves REC-020). Embeddings stay on `gemini-embedding-001`.

**Consequences:**
- The 503 that crashed the run is now retried with backoff; non-grounding load shifts to the higher-limit
  3.1-flash-lite. Critic ranking quality on 3.1-flash-lite is unverified vs 2.5 — if it regresses, bump
  `GEMINI_MODEL` back to a flash-class model (config-only). If free-tier 3.x grounding later proves reliable,
  the Explorer/scouts can move to `GROUNDING_MODEL=gemini-3.x` for higher limits. Gemma 4 31B was considered
  as a high-limit grounding option but rejected: Gemma on the Gemini API generally lacks the grounding tool
  and is a smaller model (weaker for the grounding/reasoning roles).

### ADR-043: Hardcover Lookup via Fuzzy Search + Book-by-Id (2026-06-01)
**Context:**
- `HardcoverScout` filtered editions with three exact-match clauses (`book.title _eq` AND
  `edition_format _eq "ebook"` AND US `country _eq`). These almost never all matched real data, so
  Hardcover (priority-1 scout) silently contributed nothing to web-discovered books (REC-022). Hasura
  blocks `_ilike`/fuzzy operators on the editions filter, but Hardcover exposes a fuzzy `search` query.

**Decision:**
- Two-step lookup: (1) `search(query: <title>, query_type:"Book")` — by title only (adding the author
  surfaces companion "workbook" entries) — then select the hit whose `author_names` matches and that
  has the most `users_read_count`, excluding companion titles; (2) `books(where:{id:{_eq}})` for
  description/pages/contributions/cached_tags/editions. Format/country preference is applied in Python
  over the returned editions (prefer requested format + US, else format, else any). Note: the live API
  exposes a scalar `contribution` field on `contributions` (not `author_role { name }`).

**Consequences:**
- Hardcover now returns real metadata for known titles, including ones whose stored title differs
  (`&` vs "and", articles) since matching is fuzzy. Two API calls per book instead of one (acceptable —
  priority-1 short-circuits the other scouts; Hardcover quota is generous). Companion/workbook hits are
  filtered heuristically; a future refinement could weight series/edition signals.

**Amendment (GH #230, 2026-12-25):** the title-only search is no longer the whole lookup. When
its page (10 hits) does not hold the book by its own title and the asked author, and Hardcover
found more matches than the page holds, the scout searches again for the title AND the author,
most-read first (`sort: "users_count:desc"`, 25 hits), and ranks both pages together. The
workbook the author was once left out for is still returned and still ranked below the book by
`candidate_rank` (live, "The Spanish Love Deception"). A hit the guard would refuse (another
author's, another title, a study guide or set) is never picked: the lookup answers "no record".
A lookup costs 2 requests as before when the first page holds the book, 3 when it does not,
1 when no hit is acceptable after one search, 2 after two. See bugs.md 2026-12-25.

*Amended in review (PR #331):*
- *Empty duplicates.* A hit by the asked author with no reader and no ISBN ranks below any hit
  by that author the guard can accept that has readers or ISBNs, and is not counted as a
  direct match among the results (the review's "Sorcerer's Stone" and "Sapiens" shapes). A
  new release with ISBNs and no reader yet is not empty, and an empty record is still taken
  when the author has nothing better. Such a record on page 1 does not end the search either.
  **It does not change Whirlwind:** John Ferling's "Whirlwind" (book 933297) has 0 readers but
  its search-index entry holds ISBNs (the final live run kept it), so by these signals it
  cannot be told from a new release, and it still beats his "Whirlwind: The American
  Revolution and the War That Won It" (880331). Both are his record of the same book; 933297
  gave no English ISBN.
- *Kept order.* A direct match by the book's own title still outranks one by an alternative
  title, readers only between equals. Reordering by readers first was considered and not
  adopted: readers-first would change every alias match, and the cases it would add (Whirlwind:
  880331 has 3 readers to 933297's 0) are a duplicate record of the right book by the right
  author, not a wrong book. Named as a residual instead.
- *The second search is kept for a page-1 match by alternative title or subtitle.* Skipping
  it would save a request on those lookups, but "The Eye of the World" shows why it stays:
  page 1 holds only the comic adaptation, which lists Robert Jordan and matches by an
  alternative title, and the novel is reachable only through the second search.
- *A second search that gets no answer* keeps page 1's pick, marked `lookup_incomplete`; a
  caller that names Hardcover in `must_answer` (the edition fill) gets
  `RequiredSourceUnavailableError` as for any Hardcover failure. With nothing usable on page 1
  it raises, as before. In the fast pass a reader's add goes on with page 1's record and the
  other sources. The tools that call the scout directly and keep or report its answer (the
  series backfill, the work rebuild, the narrator repair) treat such a record as a failure,
  asked again next run. The work rebuild also plans nothing from an answer of an older
  lookup that a stopped run did not ask again.
- *Residual, named:* selection reads the search index's `author_names`, the guard the book's
  `contributions`. Live they list the same people (illustrators and colourists included), so a
  hit declined as another author's would have been refused by the guard; a record whose
  index entry lacks a credit the book has is declined where it used to be fetched and
  accepted.
- *Kept answers are stamped* with `HARDCOVER_LOOKUP_VERSION` (now 2) in the series backfill's
  and the work rebuild's checkpoints; an answer without the current stamp is asked again.

*Time window (CLAUDE.md rule 8; arithmetic from the code, not measured).* A reader's add runs
the fast pass inside the request. Cloud Run's request timeout is not set in deploy.yml, so it is
the platform default (documented as 5 minutes; not read from the live service). One Hardcover
request on the search session can take four tries of 10 s each plus 0 + 2 + 4 s of backoff,
about 46 s (up to about 86 s if every try spends both its connect and read timeouts). Before
this change the Hardcover part was the search and the book request, about 92 s at that worst,
more when a refused book query was asked again thinner. The second search adds up to one such
request, about 46 s. The corroboration's lookup by ISBN is bounded: every request is sent once
with the light timeout (3.05 s to connect, 5 s to read; at most about 8 s), so its ISBN search
and up to five book requests add at most about 48 s, about 16 s when the book query is not
refused. The theoretical worst of a whole add could pass 5 minutes before this change and still
can; the new paths add at most about 94 s to it, and a failure in either keeps or drops per the
rules above without raising (outside `must_answer`).

### ADR-044: GroundedLLM Seam — Enrichment Scouts Follow AGENT_BACKEND (2026-06-02)
**Context:**
- ADR-041 made the recommendation mesh backend-selectable, but the enrichment LLM scouts stayed on
  Gemini. An `AGENT_BACKEND=claude` run (and the Flow-1 ETL) still hit the Gemini free-tier
  `generate_content` daily cap (20/day), stretching a full reading-history ingest into ~weeks (REC-024).

**Decision:**
- Introduce a `GroundedLLM` provider seam (`scouts/grounded_llm.py`: `generate(prompt, grounded=)`) with
  `GeminiGroundedLLM` (google_search) and `ClaudeGroundedLLM` (Agent SDK WebSearch, run synchronously via
  `asyncio.run`), chosen by `get_grounded_llm()` reading the SAME `AGENT_BACKEND` knob. `LLMScout` takes
  the provider (injectable); all four scouts call `self._llm.generate(...)`. Prompts, JSON parsing, merge
  and persistence are unchanged. Embeddings stay on Gemini (separate, higher quota — not the bottleneck).

**Consequences:**
- One knob flips the whole pipeline (recommendation + batch ETL) between Gemini and Claude; default is
  byte-for-byte Gemini. Claude extraction quality vs Gemini grounding is validated by a live check.
  `ClaudeGroundedLLM.generate` must be called from a synchronous context (it uses `asyncio.run`); scouts
  always are. A full ETL on Claude issues many WebSearch calls — validate Agent SDK rate limits on a
  small batch first.

### ADR-045: Conversation Seam on the Backend Protocol + CLI Chat Harness (2026-06-05)
**Context:**
- No command-line way to exercise the conversational piece. `RecommendationBackend` (ADR-041) is
  one-shot only; multi-turn (`LibrarianConversation`, ADR-036) exists only on ADK, and the Claude
  backend is a fixed pipeline of independent `query()` calls (ADR-040) with no conversational mode.
  Spec: docs/superpowers/specs/2026-06-05-cli-chat-design.md.

**Decision:**
- Extend the strategy seam with `start_conversation(user_id, on_event) -> BackendConversation`
  (`send`/`close`), so multi-turn means the SAME thing on both backends: a stateful Librarian session
  calling DB/web tools on demand. ADK wraps the existing `LibrarianConversation` (+ optional event
  callback in `asend`); Claude gains a true conversational mode via a persistent `ClaudeSDKClient`
  session on a background event-loop thread (PR #26 async precedent). Rejected: CLI-managed transcript
  replay over the one-shot pipeline (re-runs the full pipeline per turn: slow, quota-hungry, logs a
  spurious Suggestion per turn).
- **Full mesh parity on Claude** (amended same day, user decision): the Claude conversational
  Librarian delegates to the SAME specialist mesh as ADK via programmatic SDK subagents
  (`ClaudeAgentOptions(agents={"analyst"/"explorer"/"critic": AgentDefinition(prompt=<specialist
  instruction>, tools=<scoped like the ADK mesh>)})`, invoked through the `Task` tool — the analogue
  of ADK's `AgentTool`). A single-agent variant was rejected: it doesn't exercise the specialist
  prompts, and ADK-vs-Claude conversation comparisons would conflate backend with architecture.
  Cost accepted: slower turns / more Max quota per turn. VERIFY live (REC-019 pattern): subagent
  visibility of the in-process MCP server via `AgentDefinition.mcpServers=["librarian"]`.
- New `librarian` console script (argparse REPL; `--once`, `--backend`, `--quiet`, `--no-mlflow`)
  printing replies plus a compact key-event trace (`on_event(kind, detail)`).
- Each conversation is one MLflow run (experiment `librarian_conversations`: params backend/model/
  mode, per-turn latency metrics, `transcript.jsonl` artifact) owned by the CLI-layer
  `ConversationRecorder` — backends stay pure. Degradation posture: MLflow failures warn once and
  never block the chat; transcript falls back to a local gitignored `.chat_logs/<ts>.jsonl`
  (informed by the 2026-05-31 MLflow 403 bug).

**Consequences:**
- The conversational piece becomes testable on both quota pools, and ADK-vs-Claude conversations are
  comparable in the MLflow UI. The Claude one-shot pipeline is untouched. The new protocol method is
  additive (existing callers unaffected).

### ADR-046: Product Roadmap — Walking Skeleton First, Gemini-First Prod, BYOK-Ready Schema (2026-06-05)
**Context:**
- Three heavy lifts loomed unordered: web front end (Phase 4), GCP deployment, multi-user
  support. Target: friends/family soon, then open signup with a cost-recovery subscription.
  Couplings: the Claude backend's Max OAuth doesn't deploy; auth-provider choice is
  GCP-informed; multi-user expires security.md's single-user assumptions.
  Spec: docs/superpowers/specs/2026-06-05-product-roadmap-design.md.

**Decision:**
- Sequence: (0) GCP walking skeleton (Cloud Run + Cloud SQL/pgvector + CD, existing FastAPI
  scaffold, catalog restored, access-gated) → (1) multi-user foundation (users + user_id +
  default-user migration, Firebase Auth, usage metering keyed by user and key-source,
  KMS-encrypted user_credentials placeholder) → (2) front end → friends/family beta →
  (3) productization (Stripe, quotas, BYOK feature, Claude prod enablement, security
  re-review) → open signup.
- Prod LLM: Gemini-first; AGENT_BACKEND stays env-configurable in prod so Claude-via-API
  (viable per the cited mid-June 2026 Anthropic billing change) is config + container +
  metering, not architecture. BYOK: schema-ready in Lift 1, feature in Lift 3.
- Shared catalog / per-user history. MLflow+Dagster stay dev-only. DEBT-001: bulk
  enrichment remains operator-run local Dagster until demand justifies a Cloud Run Job.

**Alternatives Considered:**
- FE-first, GCP last (big-bang deploy) -> Rejected: saves the unfamiliar infra for the end
  where it is hardest to debug, and friends need auth before anything is shareable — so
  multi-user had to precede the beta regardless; skeleton-first converts deployment into
  continuous delivery from week one.
- FE before the multi-user foundation -> Rejected: would build the FE twice (once
  single-user, once against the auth'd contract).
- Claude API in prod now -> Deferred: ~5-15x flash-tier Gemini per conversation plus a
  second vendor to meter before any revenue; kept one config-change away via the
  AGENT_BACKEND seam.
- Both-LLM user-selectable tier at launch -> Rejected: dual metering and parity
  maintenance before product-market fit.

**Consequences:**
- Deployment becomes continuous from week one instead of a big-bang finale; the FE is
  built once against the auth'd contract; the most invasive work (schema) happens while
  the surface is smallest. Each lift gets its own spec/plan cycle; security.md must be
  formally re-reviewed before open signup.

### ADR-047: Lift 0 walking-skeleton infrastructure (Cloud Run + Cloud SQL + WIF CD) (2026-06-05)
**Status:** Accepted (2026-06-05)

**Context:**
- The approved roadmap (ADR-046) deferred five Lift-0 decisions: DB cost posture, access
  gate, CD shape, region/budget, and provisioning style.
- Spec: `docs/superpowers/specs/2026-06-05-lift0-walking-skeleton-design.md`.

**Decision:**
- **Database:** Cloud SQL Postgres 16 `db-f1-micro` (~$12/mo floor, accepted).
- **Access gate:** Cloud Run IAM gate (`--no-allow-unauthenticated`) until Firebase Auth
  (Lift 1) — zero throwaway code.
- **CD:** GitHub Actions auto-deploy on merge to `main` via Workload Identity Federation
  (keyless, repo-pinned).
- **Region/budget:** us-central1; $25/mo budget with 50/90/100% email alerts.
- **Provisioning:** Scripted-gcloud (`infra/` numbered scripts +
  `docs/runbooks/gcp-walking-skeleton.md`).
- **Secrets:** Secret Manager holds the full `DATABASE_URL`; Cloud Run injects secrets
  verbatim — no string composition in the app.
- **Image:** Prod image (`Dockerfile.api`) is separate from the dev image.
- **API surface:** Ported scaffold (`/health`, `/health/db`, `/history`) plus `GET /works`.

**Alternatives Considered:**
- Neon/Supabase free-tier Postgres → $0/mo but a second vendor plus a migration back to
  Cloud SQL for multi-user anyway; rejected.
- IAP or an app-level bearer gate → both discarded by Lift 1's Firebase Auth; the IAM gate
  is zero throwaway code; rejected.
- Cloud Build triggers → a second CI system, deploy visibility outside GitHub; rejected.
- Terraform from day one → two new systems at once for one environment; deferred to
  ~Lift 3.
- Stop-Cloud-SQL-when-idle → saves ~$10/mo now, breaks the moment friends have accounts;
  rejected.

**Consequences:**
- ~$12–16/mo run cost; `main` is always what's deployed (path-filtered).
- The service is invisible to unauthenticated traffic until Lift 1.
- Infra changes go through PR-reviewed scripts; drift from console click-ops is possible
  (accepted until Terraform).
- `/history` remains unpaginated (consciously deferred to the Lift 2 API-contract work —
  `/works` paginates; tracked follow-up INF-029).

### ADR-048: Lift 1 — multi-user foundation (Alembic, Firebase Auth, context-bound scoping, usage metering) (2026-06-06)
**Status:** Accepted (2026-06-06)

**Context:**
- The roadmap (ADR-046) sequences multi-user before the front end: the invasive schema
  work happens while the surface is small.
- Lift 0 (ADR-047) is live; production has a real database that must now be ALTERed for
  the first time. The single-user assumptions recorded in security.md begin to expire.
- Spec: `docs/superpowers/specs/2026-06-06-lift1-multi-user-design.md`.

**Decision:**
- **Alembic** for all schema changes from now on; autogenerated frozen baseline
  (`6c2cdc370222`) + hand-written multi-user migration (`c804d02d6fbb`); the test
  conftest builds schema via `upgrade head`, so CI proves the migrations forever.
- **users / usage / user_credentials** tables; `user_id` NOT NULL on
  reading_history/suggestions, backfilled onto the fixed `DEFAULT_USER_ID`.
- **Firebase Auth** verified by firebase-admin (ADC) in a FastAPI dependency;
  `SIGNUP_MODE` env toggle (`invite` → 403 strangers, `open` → auto-create);
  claim-by-email (requires `email_verified`) links invited rows on first sign-in,
  one-shot (a re-created Firebase account cannot re-claim a linked row).
- **Context-bound scoping:** identity rides a ContextVar set only by trusted code;
  MCP tool signatures gain NO user parameter (SEC-001 extension); tools fail closed.
  The Claude conversation captures identity at construction and re-applies it on its
  background loop thread (explicit, mutation-tested).
- **Usage metering:** one row per LLM call from both backends; best-effort in Lift 1
  (a metering failure warns and the conversation continues).
- **user_credentials** is schema-only (BYOK + Cloud KMS land in Lift 3).

**Alternatives Considered:**
- user_id as a tool parameter → relies on LLM behavior, which SEC-001 forbids; rejected.
- Per-user MCP server instances → heavier, complicates the in-process pattern; rejected.
- IAP / manual JWT verification → wrong audience / reimplements firebase-admin; rejected.
- Per-conversation usage rollups → loses multi-vendor attribution Lift 3 needs; rejected.
- JIT-only or allowlist-only provisioning → the user wants a toggle; rejected.

**Consequences:**
- Every future schema change is a migration.
- The Cloud Run IAM gate stays on through Lift 1 (two-token testing via
  X-Serverless-Authorization) and opens in Lift 2.
- The CD smoke can no longer reach `/health/db` (Firebase-gated) — it asserts
  401-enforcement instead; DB connectivity verification moves to the operator runbook.
- Prod usage rows start flowing when Lift 2 deploys the mesh.

### ADR-049: Semantic CSS design tokens + dark mode (2026-06-17)
**Context:**
- Dark mode (beta item E1) needed a color system; the frontend had ~46 hardcoded hex across 9 CSS files
  and no theming layer.
**Decision:**
- Introduce semantic CSS custom-property tokens in `index.css` (`:root` light = the prior colors;
  `:root[data-theme="dark"]` override). Component CSS uses `var(--token)` only. `theme.ts` resolves
  localStorage→OS, persists, sets `data-theme` on `<html>`; `main.tsx` applies before render; TopBar toggle.
- Split text-on-color tokens by role (`--on-accent`/`--on-danger` vs `--on-badge`) for WCAG AA contrast
  once accent/danger invert to light in dark mode.
**Consequences:**
- Light mode is pixel-identical (tokens = prior values); the token layer is the foundation the planned
  "Visual Identity v2" redesign extends (palette + type/spacing scales + component restyle).
- PR #54 (`3d2dafe`).

### ADR-050: Enrichment status DERIVED from trope presence (no status column) (2026-06-16)
**Context:**
- Beta C1/C2 needed History to show whether a book's deep (background) enrichment finished; `Work` has no
  status/`created_at` column.
**Decision:**
- Derive "enriched" from trope presence (deep pass is the only thing that adds tropes) rather than add an
  `enriched_at`/status column + backfill. History shows tropes once present, else an "Enriching…" chip.
**Alternatives Considered:**
- `enriched_at` timestamp / full status enum -> rejected: migration + backfill, and still can't cleanly
  show a true "failed" without a timeout sweep.
**Consequences:**
- No DB migration. Cannot distinguish failed/empty/never-ran from in-flight (perpetual "Enriching…") —
  logged as DEBT-035 for a future timeout sweep. PR #52 (`93c2d8f`).

### ADR-051: Deep-enrichment concurrency + memory tuning (enrich queue=4, Cloud Run=2Gi) (2026-06-23)
**Context:**
- The first real new-user bulk import OOM-stormed the deep-enrichment scouts (Trope/Style/Audiobook/
  DirectKnowledge, run via Cloud Tasks → `POST /internal/enrich/{work_id}`). The `librarian-enrich` queue
  had `maxConcurrentDispatches=1000` while Cloud Run `librarian-api` was `512Mi / cpu 1 /
  containerConcurrency=80 / maxScale=2`. Cloud Run only scales out as an instance nears its concurrency
  target (80), so a burst of deep tasks gets packed onto ONE 512Mi instance and shares it → 54 OOM kills
  (`Memory limit of 512 MiB exceeded`), 404×503 + 26×500 on `/internal/enrich`.
- No data was lost — Cloud Tasks `maxAttempts=100` retried every work through (116/116 enrich + 122/122
  import-row eventually 200, 0 permanent failures), and the fast/import phase is unaffected so the History
  UI looked complete. But it was wasteful (every 503 = a discarded LLM-scout run = wasted API spend +
  latency) and fragile (a larger import could exhaust 100 attempts and silently drop a work's enrichment).
**Decision:**
- Throttle the `librarian-enrich` queue to `max-concurrent-dispatches=4` / `max-dispatches-per-second=5`,
  and raise Cloud Run `librarian-api` memory `512Mi → 2Gi` (revision `librarian-api-00014-c87`). Applied
  2026-06-23 via `gcloud` (no code change). The **queue's concurrency is the tuning knob** — it targets
  only deep enrichment; budget **~½ GiB instance headroom per concurrent deep scout** (4 ↔ 2Gi).
**Alternatives Considered:**
- Lower Cloud Run `containerConcurrency` to force tasks across instances → rejected: it's service-wide and
  would also throttle the user-facing API on the same service.
- Serial (`max-concurrent-dispatches=1`) → rejected: too slow to drain. `8 / 4Gi` → deferred: more
  per-instance cost while active; `4 / 2Gi` is the balanced point (~4× serial throughput).
**Consequences:**
- Eliminates the OOM storm + retry waste for future imports; the affected user's data was already fully
  enriched (no re-run needed). Memory is billed only while enriching (service scales to zero when idle).
- **On any re-deploy or queue edit these settings must be preserved or the OOM returns** — flagged on the
  coordination board and in `key_facts.md` (Production). Pure infra (gcloud), no PR/code change; verified live.

### ADR-052: Genre/mood-as-trope fallback strategy — fast-pass opt-out + membership-based prune (2026-06-24)
**Context:**
- Two-phase import double-layered genre/mood "fallback" tropes onto works that also have real scout tropes
  (see bugs.md 2026-06-23). Needed (a) a persist fix so it can't recur and (b) a one-time prune of the
  existing pollution — without stripping the genre/mood matching signal from works that have NO real tropes
  (works have no embedding; matching = trope+style vectors only — memory `work-representation-embedding-gap`).
**Decision:**
- **Persist (Shape B, PR #67):** the FAST pass *opts out* of writing fallback tropes (`write_fallback_tropes`
  row flag, default True; `enrich_fast` passes False) rather than write-then-delete. The deep pass is the
  single authoritative trope write — real tropes, or the genre/mood fallback only if the deep scout returns
  none. Single-pass/one-shot callers keep the default (stopgap preserved).
- **Prune distinguisher (PR #69, supersedes #67's):** a fallback is identified by **genre/mood membership by
  name**, NOT by `justification`. A `work_tropes` link is a fallback iff `clean_trope_name(name)` is a
  non-empty subset of the work's case-folded `{genres ∪ moods}`; delete only on works that retain ≥1 genuine
  trope (cleans to something outside genres/moods). This *guarantees* no narrative trope is deleted.
- **Non-goal (deferred):** the work-representation refactor (give `Work` its own genre/mood embedding) — only
  then delete genre-as-trope fallbacks on *trope-less* works. Until then they keep their fallbacks.
**Alternatives Considered:**
- Persist "delete-on-deep-pass" (write fallbacks, deep pass deletes NULL ones) → rejected: write-then-delete
  churn + a fragile "delete NULL inside persist" contract.
- Prune by `justification IS NULL` (the original #67 design) → **rejected after a prod dry-run flagged real
  tropes for deletion** (see the 2026-06-24 bug entry): many real scout tropes have NULL justification
  (semantic-collapse "attractor" canonicals), so justification conflates real tropes with fallbacks.
**Consequences:**
- Imports no longer accumulate a throwaway fallback layer; the corrected prune removes ~394 genre/mood links
  across 123 works while keeping every narrative trope. Trade-off: during the fast→deep gap (or a permanently
  failed deep pass) an imported book shows genres/moods but no tropes until deep enrichment lands.
- Surfaced a separate, larger trope-quality issue: **semantic over-collapse** (the attractor canonicals) —
  filed as GH #70 (enhancement). That, not the fallback layer, is the main lever on recommendation quality.

### ADR-054: Style radar via embedding-projection binning + additive degrade-safe /analysis fields (2026-06-25)
**Context:**
- The Analysis viz upgrade (#13) wanted a "style radar" for the user's reading. Literary style is stored
  CATEGORICALLY (`Style` name + 1536-d embedding, linked via `AuthorStyle`/`WorkStyle` with an
  `attribute_type`), but a radar needs a numeric magnitude per axis.
- Wanted a binning that's honest, maintenance-free, and a small backend deliverable alongside the frontend.

**Decision:**
- Bin each categorical style value to 0–1 by **projecting its existing `Style.embedding` onto a per-axis
  bipolar anchor pair** (low-pole vs high-pole phrase), embedded once in the same space
  (`gemini-embedding-001`, SEMANTIC_SIMILARITY, 1536-d) and cached:
  `score = clamp(dot(v−low, high−low) / dot(high−low, high−low), 0, 1)`. Module: `api/analysis_style.py`.
- Only the **8 ORDINAL** attributes go on the radar (pace, density, depth, inner_focus, humor,
  warmth [= `emotional_distance` inverted], lexicon, world_building); **NOMINAL** ones (tone, prose style,
  dialogue, perspective) have no axis → they feed a **style word cloud**. Per read-work style =
  author `AuthorStyle` baseline overlaid with `WorkStyle` overrides; aggregate over the user's shelf.
- Surface two **ADDITIVE** fields on `GET /analysis` — `style_radar` + `style_cloud` — no schema/migration.
  The endpoint MUST NEVER 500 from scoring: no embedder OR any embed failure (bad/invalid key, quota,
  network) → radar degrades to all-null; the anchor cache is published only on full success (atomic rebind,
  guarded by a `threading.Lock` + double-checked locking).

**Alternatives considered:**
- Curated phrase→score lookup per axis → rejected: brittle to new scout phrases, needs upkeep. Projection
  reuses embeddings already stored and is maintenance-free.
- Give `Work` its own embedding / numeric style columns → larger refactor (the work-representation gap), deferred.

**Consequences:**
- A radar that self-calibrates as the style vocabulary grows; nominal styles aren't wasted (cloud).
- One embedding burst for the 16 anchors per process (cached). CI has no valid key → radar shows
  null / "Gathering your style…" (frontend degrades); prod has the key, so it populates live.
- Deferred fast-follows: per-author comparison radar (#71), DB-level `Style.name` canonicalization (#72).
- Shipped via PR #74. The "never 500 on embed failure" rule was missed initially and caused a CI failure
  (see bugs.md 2026-06-25) — the degrade path now has a unit test.

### ADR-053: Library-picker search via a committed static directory snapshot (2026-06-25)
**Context:**
- The library-links feature (#57) needs a "find your library" search for the Settings picker. The initial
  cut called OverDrive's unofficial Thunder `GET /v2/libraries?query=` — but **that endpoint ignores the
  `query` param entirely**: `query=seattle`, `query=king county`, and even `query=zzzzznomatch` all return
  the identical full list of **12,963 libraries** (same `totalItems`, same first page). So the picker was
  just showing the first 24 of *everything* regardless of input ("not all libraries showing up"). Probed
  `q`/`search`/`searchTerm`/`libraryName`/`name`/`websiteName` (all ignored) and `/v2/libraries/search`
  (treated as a slug → "Library not found"). Libby's real autocomplete host (`autocomplete.api.overdrive.com`)
  is gated (403, even with a libbyapp Origin/Referer).
**Decision:**
- Ship a **committed static snapshot** `src/agentic_librarian/availability/library_directory.json` (12,963
  `{slug, name}` records, ~850 KB), regenerated by `scripts/fetch_library_directory.py` (pages the directory
  at perPage=100 — the cap — across ~130 pages). `availability/directory.py` loads it once (`lru_cache`) and
  `search(q)` does a case-insensitive substring filter, prefix-matches ranked first, capped at 25. The
  `/libraries/search` endpoint calls `directory.search` (no network, so the old `ThunderError`→503 path is
  gone). Removed the now-dead, query-ignoring `overdrive.search_libraries`; `fetch_media` (real availability)
  stays.
**Alternatives Considered:**
- **Live fetch + server cache (option B)** — fetch all ~130 pages on first search, cache with a long TTL,
  self-updating. *Pros:* new libraries appear without re-running a script; no committed data file. *Cons:*
  first search on a cold Cloud Run instance pays ~130 requests (~30s) against the flaky unofficial endpoint;
  per-instance cold caches under autoscale; more moving parts. **Deferred → GH #75.**
- **Find the real search param / autocomplete endpoint** — rejected: none exists publicly (query ignored;
  autocomplete host 403-gated); reverse-engineering it would be fragile.
**Consequences:**
- Search is instant and has **zero runtime dependency** on the broken/fragile endpoint. Trade-off: the
  snapshot is near-static but goes **stale** until `scripts/fetch_library_directory.py` is re-run (acceptable —
  libraries change rarely; a scheduled refresh is the natural middle ground, noted in #75). ~850 KB of
  reference data is committed to the repo. Isolation of the unofficial Thunder API is unchanged (still only
  `overdrive.py`, now availability-only).

### ADR-055: Same-origin Firebase auth helper via FastAPI reverse-proxy (fixes Safari-mobile sign-in) (2026-06-26)
**Context:**
- A Safari-mobile user could not load the app (#78): Firebase Auth threw "Unable to process request due to
  missing initial state … storage-partitioned browser environment." Root cause = **storage partitioning**, not
  a code bug. The SDK loads its OAuth helper from `https://{authDomain}/__/auth/{handler,iframe}`; `authDomain`
  is `agentic-librarian-prod.firebaseapp.com` while the app is served **same-origin from Cloud Run** on
  `librarian-api-….run.app` — a different registrable domain. The helper writes the OAuth "initial state" to
  `sessionStorage` on the `firebaseapp.com` origin; Safari ITP isolates that as third-party, so the state is
  gone on return. The error names `signInWithRedirect` even though we call `signInWithPopup` because Safari/iOS
  proactively inits the redirect/iframe path (`_shouldInitProactively`) — so popup↔redirect swaps don't help.
  This is industry-wide (Firefox TCP, Chrome Privacy Sandbox), not Safari-only; the only real fix is a
  **same-origin auth helper**.
**Decision:**
- Reverse-proxy Firebase's `/__/auth/*` helper through the FastAPI container that already serves the SPA, and
  set the browser `authDomain` to the app's **own** origin at runtime (`window.location.host`). New router
  `api/firebase_auth_proxy.py` (`GET /__/auth/{path}`) forwards to `https://{FIREBASE_AUTH_UPSTREAM}/__/auth/...`
  (env, default `agentic-librarian-prod.firebaseapp.com`) — **fixed path prefix + fixed upstream host, never
  derived from request input** (no open-proxy/SSRF). Async `httpx`, streamed passthrough of status/Content-Type/
  cache headers, relax upstream `X-Frame-Options: DENY`→`SAMEORIGIN`, registered **before** the SPA catch-all.
  Frontend `auth/firebase.ts` resolves `authDomain = window.location.host` on a non-localhost browser host (env
  fallback for dev/tests), keeps `signInWithPopup` primary, adds `getRedirectResult` on load. Needs **no Google
  OAuth client edits** (registered `redirect_uri` stays on `firebaseapp.com`; proxy forwards the final leg
  same-origin) and **no pipeline change**. Spec: `docs/superpowers/specs/2026-06-26-safari-mobile-auth-fix-design.md`.
**Alternatives Considered:**
- **Migrate frontend to Firebase Hosting (Option B)** — Hosting serves `/__/auth/` natively + free CDN + first-class
  custom domains, but adds a second deploy surface, API rewrites, and CORS/header-forwarding; too big for a
  production hotfix. **Deferred → GH #79** (the deliberate future-evolution path).
- **Stand up a custom domain now (Option C)** — forces a domain decision now to fix a bug and still needs the proxy
  (= A + a domain purchase). A nicer domain doesn't require Hosting anyway (Cloud Run domain mapping). **→ #79.**
- **Switch popup→redirect / vice-versa** — doesn't address partitioning; rejected.
**Consequences:**
- Fixes #78 for real Safari-mobile users with a small, bounded, reversible change on the existing single-origin
  architecture; pre-empts the same breakage on Chrome/Firefox. Auth state stays per-browser (no shared server
  state → no new concurrency class); the proxy is stateless (worst case a transient 502 for one user). Trade-off:
  auth-helper traffic (per-sign-in, tiny, cacheable) now rides Cloud Run instead of Firebase's CDN — fine at this
  scale; CDN-level static delivery is #79. **Forward-compatible:** runtime `authDomain` carries unchanged onto a
  future custom domain or Hosting migration; under Hosting the proxy can simply be retired.

### ADR-056: Word cloud rebuild on @isoterik/react-word-cloud's useWordCloud hook (2026-06-26)

**Context:**
- GH #83: the Analysis word clouds (signature tropes + style) shipped in the viz upgrade (#74) read like a ranked list — a `flex-wrap` of words sorted largest→smallest with big gaps, no packing, no rotation, and wordy/`/`-joined labels.
- We wanted a real packed "Wordle" cloud (spiral packing, rotation, accentuated size) without re-inventing the layout, while keeping our `--cat-*` palette + Literata + light/dark theming and degrading safely in jsdom tests.

**Decision:**
- Build on **`@isoterik/react-word-cloud` v1.3.0** (d3-cloud under the hood) via its low-level **`useWordCloud` hook**, rendering the SVG `<text>` ourselves so colour/font/theme stay under **className + CSS** control (SVG `fill` can't resolve `var()` as a presentation attr — same constraint as Recharts).
- Cloud-local text preprocessing (`wordCloudText.ts`): split `/`-joined labels, strip a leading article, merge case-insensitive duplicates summing counts. Full names are preserved everywhere else.
- Size via a power curve with a **width-responsive max** (`clamp(round(width*0.11), 36, 60)`) so the largest word caps ~38px on mobile / 60px desktop and never dominates a narrow column; deterministic ~70/30 rotation via a stable per-word hash.

**Alternatives Considered:**
- **`adorable-word-cloud`** → rejected: pre-1.0 (v0.1.2), untouched since Aug 2024, hard-depends on ALL of d3 (`^7.9.0`), no custom-render escape hatch for theming.
- **Raw `d3-cloud`** → same engine, but we'd hand-write the React glue, async handling, and types `react-word-cloud` already provides.
- **Python word-cloud packages** → rejected: generate a static raster, breaking the client-side JSON data flow and giving no light/dark theme reactivity.

**Consequences:**
- One new runtime dep (scoped d3 modules, not full d3). Drop-in: `<WordCloud items={Ranked[]} />` contract unchanged; both call sites + `AnalysisView` untouched.
- **`useWordCloud@1.3.0` silently ignores a `random` option** (it neither destructures nor forwards it to d3-cloud's `computeWords`), so a seeded layout isn't available via the hook — placement uses `Math.random` (fresh arrangement per page load; fine for a cloud). See bugs.md 2026-06-26. **Layout stability across re-renders/theme toggles instead comes from MEMOISING the hook inputs** (the mapped words + `useCallback`'d accessors) so the layout effect only re-fires on a real word/width change — not a seed.
- jsdom can't run d3-cloud's canvas, so the component degrades to a `role="img"` aria-summary that unit tests assert on; real visual proof is the QC harness (mobile + desktop, both themes).

### ADR-057: Canonical host via Cloud Run domain mapping on apex shelfwright.app (2026-07-11)
**Context:**
- #78 (ADR-055) set `authDomain = window.location.host`, so every serving hostname must be
  registered on the Web OAuth client or new users hit `redirect_uri_mismatch` (prod incident
  2026-07-06, bugs.md). Cloud Run exposes ≥2 hostnames; the durable fix is ONE canonical host.
- The product is now named Shelfwright; the operator registered `shelfwright.app` (Cloudflare).
- Options costed in the 2026-07-07 #79 spec: Firebase Hosting (~$1/mo, but splits the
  single-origin app and routes SSE through Hosting rewrites), Cloud Run domain mapping
  (~$1/mo, least change), LB + serverless NEG (~$19–20/mo floor).
**Decision:**
- **Cloud Run domain mapping on the apex `shelfwright.app`** (service `librarian-api`,
  `us-central1`). Single origin preserved — the #78 auth proxy and SSE `/chat` are untouched;
  `authDomain` simply resolves to the canonical host. `www` 301s to the apex at Cloudflare
  (proxied record + redirect rule; never reaches Cloud Run). Apex records are grey-cloud
  (DNS only) — orange-cloud blocks Google's managed-cert issuance.
- `run.app` hosts stay registered and serving through the transition; only
  `shelfwright.app` is handed out.
- **LB + serverless NEG documented as the trigger-based upgrade path** (SLA / unsupported
  region / CDN / custom TLS policy), additive swap — see the #79 spec.
**Consequences:**
- New-user OAuth registration churn ends: one canonical host, registered once
  (Firebase Authorized domains + Web OAuth redirect URI/JS origin).
- Accepts Cloud Run domain mapping's "Preview" status at friends-and-family scale.
- Rollback = delete the mapping; `run.app` never stops serving.

### ADR-058: Startup migration guard — a schema-behind deploy fails the revision (2026-07-12)
**Context:**
- deploy.yml has no alembic step by design (migrations are operator-manual, lift1 runbook), but
  nothing enforced the migrate-before-merge ordering: a merged migration PR deployed against an
  un-migrated prod DB → runtime 500s the /health smoke can't see (GH #92, 2026-07-02 review).
- Alternatives: a workflow-side DB query (hands prod DB credentials to CI) or a
  /health/migrations smoke assertion (checks only after traffic has shifted; and the deployer
  cannot mint Firebase tokens to pass the auth gate).
**Decision:**
- `db/migration_guard.py`, called in the FastAPI lifespan: compare the DB's `alembic_version`
  to the image's migration head (`alembic/` + `alembic.ini` now ship in the prod image). On
  mismatch (or missing alembic_version table, or ≠1 heads) the container exits → the Cloud Run
  revision never goes ready → the deploy fails while traffic keeps serving the old revision.
- DB **unreachable** only warns and continues: transient DB blips must not kill scale-from-zero
  cold starts, and the in-runner docker smoke boots with a bogus DATABASE_URL by design.
- `MIGRATION_GUARD=off|0|false` is the emergency bypass (e.g. deploying the fix for a bad
  migration). The test suite defaults it off in conftest; the guard's unit tests re-enable it.
- DB **ahead** (version unknown to the image) → warn + continue — preserves the runbook's
  migrate-before-merge window (old-revision cold starts keep serving after prod is migrated)
  and lets an older image roll back after a migration without `MIGRATION_GUARD=off`; only
  DB **behind** (known non-head revision) fails the revision.
**Consequences:**
- Migrations stay manual; the mismatch is now loud and self-rolls-back instead of silent 500s.
- Any deploy path is covered (workflow or manual gcloud), with no DB credentials in CI.
- A forgotten alembic COPY in Dockerfile.api fails the runner smoke test (guard raises on a
  missing script dir), so the guard cannot silently vanish from the image.

### ADR-059: Off-loop tool execution + sessions never span external calls (2026-07-12)
**Context:**
- ADK FunctionTool runs sync tools inline on the uvicorn event loop; every mesh tool was
  sync, the auth dependency did sync verify+DB per request, and import commit enqueued up
  to 2000 Cloud Tasks synchronously — one slow operation stalled every user on the
  instance (GH #93). Enrichment/availability held DB sessions open across scout/LLM/
  Thunder calls — minutes idle-in-transaction, pool exhaustion, a wide #95 TOCTOU window
  (GH #94). Chat's add-book ran the full 6-scout enrichment inline (~1-2 min in-chat).
**Decision:**
- `make_async_tool` (signature-preserving `asyncio.to_thread` wrapper) on all 11 mesh
  FunctionTools; auth's verify+DB body via to_thread (ContextVar set stays in the
  coroutine); Cloud Tasks clients cached at module level; commit's enqueue loop off-loop.
- The session rule: read-session → external work with NO session → fresh write-session
  that re-checks dedup. Applied to two_phase fast/deep, availability (three-phase batch),
  and the chat discovery tool.
- Chat add-book re-routed through the two-phase path (fast pass + queued deep pass) —
  user-approved contract: the Librarian announces background analysis and never anchors
  trope-based recommendations on a deep-pending work in the same turn. Tool contract
  (`str | None`) unchanged for the pipeline/Claude-backend callers.
- Pool overflow started at 5, not the PR-A interim 10 or a tight 2: embedding calls
  (search tools, persist-time standardize_trope/style) still ran inside sessions, so a
  Gemini 429 burst could stretch sessions to minutes even after #94.
**Consequences:**
- One user's enrichment can no longer brown out the instance; chat adds return in seconds.
- The deep pass now re-scouts outside any transaction: a late transient failure re-pays
  nothing already persisted, and dedup re-checks close the widened race window.
- to_thread runs on the loop's default executor, pinned to 32 workers in the API lifespan
  (Python's own default is min(32, cpus+4) ≈ 5-6 on Cloud Run's 1 vCPU — too small once
  every auth resolve and tool body shares it); the enrich/import queues (4/5 concurrent)
  remain the heavy-work throttles.
- GH #123 resolved (2026-07-12): `collect_embedding_texts` (etl/persist.py) warms
  `get_cached_embedding`'s LRU for every trope/style text a row will standardize BEFORE
  two_phase's write session opens, and the two mcp search tools warm their target
  trope/style texts before their read session opens — so persist-time
  standardize_trope/style and the search tools' `_get_embedding` calls are cache hits,
  not network round-trips, inside any session. Pool overflow tightened 5 → 2
  (db/session.py); two residuals remain: a warm-FAILURE degrades to in-session embeds via
  `_safe_standardize` (bounded: enrich queue is 4-concurrent; PR-D's requeue sweep is the
  recovery), and `/analysis` embeds ~24 radar anchor texts inside its session once per
  process (first call only, then module-cached).

### ADR-060: Constraint-backed get-or-create + advisory-lock works dedup + gated backfill (2026-07-12)
**Context:**
- Every "look up or create" site in the codebase was a bare SELECT-then-INSERT with no DB
  backstop — a race between two concurrent writers (two chat sessions adding the same book,
  a bulk import overlapping a fast-add) could both miss the SELECT and both INSERT,
  producing duplicate Authors/Narrators/Editions/reading_history/suggestions rows. `log_suggestion`
  (mcp) had ZERO dedup while the import worker's `_upsert_suggestion` was idempotent — this
  asymmetry is #88's likely root cause. Editions had three get-or-create sites, one
  (`etl/ingest.py`'s `to_models` generator) entirely unguarded. The corrected #69 fallback-trope
  predicate (structural: clean-name ⊆ genres∪moods, case-folded) had already taught the
  project's hardest lesson about backfills — never trust a sometimes-populated column as a
  class label; group on real relationships or normalized values instead.
- Works have no natural cross-table unique key (title+author spans the Work/Author/
  WorkContributor tables), so a DB-level unique constraint isn't directly expressible the
  way it is for Authors/Narrators/Editions.
- Spec: `docs/superpowers/specs/2026-07-12-phase6-3-data-integrity-design.md` (PR-D design,
  "Dedup backfill (THE USER GATE)"); user ground rule (2026-07-12): prod backfills/migrations
  require a dry-run report + user approval before applying.
**Decision:**
- **Five unique indexes** added in migration `48e3762d6c0c`: `uq_authors_name_lower`
  (`lower(name)`), `uq_narrators_name_lower` (`lower(name)`), `uq_editions_work_format`
  (`work_id, format` with `NULLS NOT DISTINCT`, PG16), `uq_reading_history_user_edition_date`
  (`user_id, edition_id, date_completed`), `uq_suggestions_active` (`user_id, work_id` WHERE
  `status = 'Suggested'` — partial, so historical non-active suggestions can repeat).
- **`works.deep_enriched_at` backfill** — the same migration structurally stamps
  `deep_enriched_at = now()` for every work with any `work_tropes` row (evidence it already
  went through the deep pipeline) immediately after adding the column, so the #97
  `--requeue-unenriched` sweep's first run reports only genuine gaps instead of the entire
  pre-existing catalog.
- **`db/get_or_create.py`** — two helpers, both SAVEPOINT-scoped (`session.begin_nested()`)
  so a rolled-back insert doesn't kill the caller's outer transaction: `get_or_create`
  (query → insert → on `IntegrityError` re-query with the SAME `filter_by(**filters)`
  predicate — correct when the DB constraint matches the filter 1:1, e.g. editions,
  reading_history, suggestions) and `insert_or_requery` (for sites where the constraint is
  NOT an exact-match predicate, e.g. authors/narrators' `lower(name)` unique fires on a
  case-variant that an exact `filter_by(name=...)` re-query would miss — callers keep their
  existing case-insensitive first-query and supply a matching `requery` callable for the
  recovery path). Adopted at: authors/narrators and all edition sites in `persist.py`,
  `two_phase.add_read_event`, reading_history (date-guard plus the constraint as backstop),
  suggestions (worker's `_upsert_suggestion` AND `log_suggestion`, which gains dedup for the
  first time — closes #88's root cause).
- **Works dedup = advisory lock, not a unique constraint**: `enrich_fast`'s write session
  runs `SELECT pg_advisory_xact_lock(hashtext(:k))` (key = normalized `title|author`,
  Postgres-only, skipped on sqlite test URLs) before its dedup re-check, serializing
  concurrent same-book creators without needing a cross-table DB constraint. Xact-scoped —
  released on commit.
- **The gated backfill** (`etl/dedup_backfill.py` + `scripts/clean_catalog.py
  --dedup-for-constraints`): a `plan_dedup`/`apply_dedup` split, read-only plan then apply-
  exactly-what-was-planned (never re-derived at apply time, so a row that vanished between
  plan and apply is skipped and counted, not silently re-planned). Seven structural
  classes — duplicate authors/narrators (survivor = most-linked row, ties broken by lowest
  id; Author/Narrator have no `created_at` so "oldest" isn't available), duplicate editions
  (per `(work_id, COALESCE(format,''))`), exact-duplicate reading_history and Suggested
  suggestions (keep oldest), orphan authors (zero `work_contributors` AND zero
  `author_styles` — computed against CURRENT state, not simulated against this run's own
  not-yet-applied author merges, by design), and `duplicate_works_report_only` (normalized
  title+author collisions — REPORT ONLY, never applied; work merges are complex enough that
  the operator triages case by case). Every class groups on real relationships or
  normalized values — never a sometimes-populated column — the #69 lesson made structural
  policy here, not just a one-off fix.
- **Apply-time drift cross-check** (added after PR-D's own dedup-planner review surfaced
  the gap): `--apply` is a separate invocation from the reviewed dry-run and re-plans from
  scratch against prod's live state. `plan_id_set`/`plan_delta` turn a plan into a per-class,
  **operation-tagged** id set (`merge:`/`repoint:`/`delete:`/`report:` prefixes, so an id
  whose operation flipped between the reviewed report and the fresh plan — e.g. a concurrent
  write turns a reviewed `repoint` into a `delete` — surfaces as a new token, not an
  unchanged bare id) and the CLI refuses `--apply` outright if the fresh plan contains
  anything the operator's reviewed report doesn't cover, writing a fresh report for
  re-review instead of proceeding. Ids that only vanished (rows deleted/changed since
  review) are fine and apply normally under ordinary `skipped_stale` accounting.
- Full rollout mechanics (pg_dump, dry-run review, apply, `alembic upgrade head`, merge,
  post-checks): `docs/runbooks/phase6-3-schema-rollout.md`.
**Alternatives Considered:**
- A cross-table unique constraint on works (normalized title+author) → rejected: the
  natural key spans Work/Author/WorkContributor, so it isn't expressible as a single-table
  index the way editions/authors/narrators are; the advisory lock plus a report-only sweep
  covers the concurrency risk without a schema contortion.
- Simulating orphan-author detection ahead of this run's own not-yet-applied merges →
  rejected: would make the plan's ids depend on the plan's own outcome, breaking "apply
  exactly what plan showed"; a documented re-run-until-clean loop is simpler and honest
  about the ordering.
- Trusting the dry-run's in-memory plan at apply time (no re-plan, no drift check) →
  rejected during PR-D's own review: the two invocations are minutes apart in practice and
  live traffic could create genuinely new duplicates in the gap: applying blind would defeat
  the user-gate's purpose.
**Consequences:**
- `IntegrityError` on a get-or-create race is now a recoverable re-query, not a crash or (in
  request-serving code) a 500 — the exact bug class the SELECT-then-INSERT pattern always
  risked.
- `log_suggestion` deduplicates for the first time, closing #88's likely root cause; note
  left on #88 when closing.
- The gate refuses to apply a stale or drifted plan rather than silently including duplicates
  the operator never reviewed — the review step is load-bearing, not decorative.
- `etl/ingest.py`'s `to_models()` generator remains intentionally unguarded: it's exercised
  only by `test_ingest.py`, has no live call site (the real ETL write path is
  `enriched_metadata` → `persist_enriched_work`, already constraint-backed), and is
  adjudicated dead code rather than retrofitted — a future removal is a cheap, safe cleanup,
  not urgent.
- The `duplicate_works_report_only` class is a standing, not-yet-actioned list after this
  rollout — a genuine work-merge tool is future work if the list proves large enough to
  matter in practice.
- Orphan-author counts can recur after any future author-merge (this rollout's own dedup
  apply included) — the runbook documents a re-run-until-clean loop rather than promising a
  single pass is sufficient.

### ADR-061: History format edit = edition repoint + targeted "format-completion" pass (2026-07-18)

**Context:**
- Users need to correct a history entry's format (e.g. logged as ebook, actually listened as audiobook). `format` lives on `Edition` — a SHARED catalog object under `uq_editions_work_format` — not on the per-user `ReadingHistory` row, and audiobook is enrichment-significant (narrators/audio minutes come only from the audiobook scouts; each format's edition carries its own ISBN/pages).
- Spec: `docs/superpowers/specs/2026-07-18-history-format-edit-design.md`; shipped via PR #147.

**Decision:**
- A format change **repoints** the history row to the sibling `(work_id, format)` edition (case-insensitive reuse, then `get_or_create`); the old edition is never mutated or deleted.
- Collisions with `uq_reading_history_user_edition_date` → **409, keep both rows** (human-readable detail; whole PATCH rolls back). Pre-checks run on computed final values BEFORE any ORM mutation (autoflush — see bugs.md 2026-07-19).
- Missing metadata on the target edition triggers an **async targeted completion pass** (`POST /internal/complete-edition/{work_id}?format=…`, existing enrich queue + OIDC gate): fast API scouts for ISBN/pages/audio on ANY format, audiobook scouts + per-narrator styles for audiobooks, and **never** `LLMTropeScout`/author-work-style scouting. Persistence via `merge_edition_and_narrators`, extracted verbatim from `persist_enriched_work`.
- Completion-pass "empty" (including all-scouts-failed — `ScoutManager.enrich` swallows per-scout exceptions) is a FINAL 200, not a retry: the entry is already saved and a later format change re-triggers completion. Amended 2026-12-25 (GH #304): with one exception. When Hardcover did not answer (rate-limited, timed out, refused, its key refused) the pass stores nothing and answers "source_unavailable"; the endpoint answers 503, the queue delivers the task again, and the sixth run gives it up with `reason: hardcover_unavailable` in its completion line. A fill completed from the other sources alone was second-best and, since the operator sweep only plans empty editions, permanent (bugs.md 2026-12-25). "Empty" is still final when Hardcover answered that it has no such book.

**Alternatives Considered:**
- Mutate the edition's format in place → corrupts other users' history + collides with the unique index. Rejected outright.
- Reuse the full deep pass (`enqueue_enrichment`) → re-buys the paid trope/author-style LLM pass per flip, muddies `deep_enriched_at`/poison-retry gating tuned for first-time enrichment, and is unnecessary — ISBN comes from the fast scouts' format-matched edition selection. Rejected.
- Sweep-only backfill → the requeue sweep targets un-enriched works, not enriched works missing per-format edition data; gaps would persist indefinitely. Rejected.

**Consequences:**
- Any format flip costs at most 2 API calls (+2–4 LLM calls for audiobook targets) instead of a full deep pass.
- Orphaned editions (no history rows) are left in place as catalog objects — harmless, reused on the next flip to that format.
- A transient all-scouts outage during completion leaves the edition metadata-less until a later format change re-triggers it (documented, deliberate; no dedicated backfill sweep). Amended 2026-12-25 (GH #304): a Hardcover outage is retried for about five minutes first (above), and since PR #311 the operator sweep (`etl/edition_fill_sweep.py`) plans an edition that is still empty.
- Legacy non-vocab format strings (e.g. "Audiobook", "e-book") remain in the catalog; the PATCH vocab-gate stops NEW junk and the edit view is a per-entry manual remedy — bulk normalization is GH #81's scope.

### ADR-062: Neutral pick removal ('Removed') + history→picks auto-resolution (2026-07-19)

**Context:**
- GH #130: removing a pick for shelf-tidying (duplicate, already in history) forced a false
  "Not for me" ('Dismissed') — a permanent negative record the Librarian charter acts on.
- Books added to history (add-a-book, chat, CSV import) left matching active picks stale;
  only the "✓ I read this" prefill flow cleared its pick, client-side and racily.

**Decision:**
- New terminal `Suggestions.status` value `'Removed'` (UI: "Not right now"): neutral, keeps
  the row (provenance/audit), frees the partial-unique active slot so the title may resurface.
- Pick auto-resolution in `two_phase.add_read_event` (the choke point all four history-writing
  paths share): active 'Suggested' row for (user, work) flips to 'Read' in the same
  transaction, on both branches (incl. already_logged). `POST /books` reports `pick_resolved`.
- Chat parity: `'Removed'` added to MCP `_SUGGESTION_STATUSES` + one charter line (both
  prompt copies) distinguishing neutral removal from 'Dismissed'.

**Alternatives Considered:**
- Hard-delete the suggestion row -> rejected: loses pitch provenance, irreversible fat-finger.
- Post-submit dialog / auto-resolve+undo on add-a-book -> rejected (user decision): the book
  was just logged as read; no realistic "no" answer. "Not right now" is the escape hatch for
  the rare twin-work miss.
- Resolution only in POST /books -> rejected: chat + import adds would keep leaving stale picks.

**Consequences:**
- Adding to history resolves any pick active at that moment ('Suggested' → 'Read' in the same
  transaction); a pick created LATER for an already-read work stays active (re-pitching read
  books is a supported re-read flow).
- 'Suggested'→'Read'/'Removed' flips cannot violate the partial unique index (predicate binds
  only 'Suggested') — no guarded-flush choreography needed, unlike the history-edit path.
- The client-side exact-id resolution in the "✓ I read this" prefill flow is retained as a
  belt-and-suspenders for fast-pass twin-work misses; double-resolution is idempotent.
- Historical 'Dismissed' rows are not reclassified.

### ADR-063: Known local-only test failures are a named set; CI is their gate (2026-07-25)

**Context:**
- A fixed ~7-test set fails on the local host but passes in cloud CI, and reviewers kept
  burning time `git stash`-ing + rerunning to "confirm they're pre-existing" (guidance #9).
- Two distinct causes were conflated as "some env failures":
  (A) live external API/network tests, and (B) an optional dependency missing locally.

**Decision:**
- Treat these as a NAMED, enumerated set (listed in CLAUDE.md "Known local-only test
  failures"), not a vague "~5 failures". When ONLY this set fails locally, name it and
  proceed — do NOT stash-verify. Stash-verification is reserved for UNEXPECTED failures.
- Cause A is the `api_dependent` pytest marker (already defined in `pyproject.toml`,
  intent: "skipped in pre-commit"): 5 tests in `test_agent_runtime.py` +
  `test_metadata_scout.py`. The marker is the correct differentiator; `-m "not api_dependent"`
  deselects them locally today.
- Cause B is the optional `claude` extra (`claude_agent_sdk`) not installed locally: 2 tests
  in `test_usage_recording_backends.py` that import `agents.backends.claude` WITHOUT the
  `pytest.importorskip("claude_agent_sdk")` guard their siblings use, so they ERROR not SKIP.

**Alternatives Considered:**
- Keep documenting a manual "stash to verify" dance -> rejected: it is the cost this ADR
  removes; a named set + CI-as-gate is cheaper and less error-prone.
- Add a brand-new marker for the live tests -> rejected: `api_dependent` already exists and
  already tags all 5; the gap is wiring, not taxonomy.
- Delete/disable the live + claude tests -> rejected: they are real coverage that must run
  in CI (with keys + the extra); the fix is skip-when-unavailable, not removal.

**Consequences:**
- CI remains the gate for all of these (it has the keys and installs the extra).
- Durable fix (DONE, same #151 branch): rather than the originally-sketched conftest hook,
  the simpler and more consistent fix was to put CI's exact filter in pytest `addopts`
  (`-m "not api_dependent and not slow and not live"`) so a bare local `pytest` matches the
  CI selection and is green, plus `importorskip("claude_agent_sdk")` on the two unguarded
  Cause-B tests. Chosen over the conftest `pytest_collection_modifyitems` approach because CI
  already uses this exact `-m` string on the CLI (which overrides `addopts`), so local now
  simply mirrors CI with one line and zero coverage risk. Result: `test/unit` = 835 passed,
  5 skipped, 5 deselected, 0 failed. CLAUDE.md's "stash-verify" subsection is now retired.
- `db_integration` deselection is unaffected — that path still works via the conftest hook
  (it is orthogonal to the `-m` marker filter).

### ADR-064: Automated PR review = Claude Code GitHub Action, job-scoped token, strict read-only tools (2026-12-09)

**Context:**
- Gemini Code Assist's consumer PR review (the house "Gemini reviews each PR" step) was
  sunset 2026-07-17, so PRs were getting no automated review.
- The repo is public, and the reviewer authenticates with the owner's personal Claude
  subscription token (`CLAUDE_CODE_OAUTH_TOKEN`), so the job must never run on untrusted
  code or prompts, and the reviewer must be unable to change the repo.

**Decision:**
- `.github/workflows/claude-review.yml` runs `anthropics/claude-code-action` (v1, SHA-pinned
  to v1.0.296) in automation mode on `pull_request` (opened / synchronize /
  ready_for_review / reopened). Drafts, fork PRs and Dependabot PRs are skipped by the job
  `if:`; a same-repo PR with the secret missing FAILS with a named error (a silent skip
  would let PRs merge looking reviewed).
- GitHub auth is `github_token: ${{ secrets.GITHUB_TOKEN }}` under workflow permissions
  `contents: read` + `pull-requests: write`. "Cannot push" is therefore enforced by the
  platform, not by the prompt. Comments are authored by `github-actions[bot]`.
- `--permission-mode default` + an explicit `--allowedTools` list (Read/Glob/Grep, the
  inline-comment MCP tool, `gh pr view|diff|comment`) + `--disallowedTools Edit,Write,NotebookEdit,WebFetch,WebSearch`. The action's
  default auto mode is opted out of because the docs say it can pass calls outside the list.
- The prompt points the reviewer at CLAUDE.md's verification mentality; one summary comment
  kept current with `gh pr comment --edit-last --create-if-none`, plus inline comments.
- Findings never fail the check. Only infrastructure errors do (missing secret, auth,
  timeout, action crash).

**Alternatives Considered:**
- Claude GitHub App auth (the documented default: `id-token: write`, comments as
  `claude[bot]`, `use_sticky_comment` + `track_progress`) -> rejected for now: needs the App
  installed with its full permission set (Contents/Workflows read+write and more), and the
  App token is not bounded by the workflow `permissions:` block. To switch: install the App,
  drop `github_token`, add `id-token: write`.
- Anthropic's managed Code Review product (no workflow file) -> not evaluated here; revisit
  if maintaining the prompt becomes a chore.
- The `code-review` plugin skill (`/code-review:code-review --comment`) -> rejected: it skips
  PRs that already carry a Claude comment and cannot carry this repo's review charter.
- `pull_request_target` to cover forks -> rejected: secret-bearing job on untrusted input.
- Floating `@v1` tag -> rejected in favour of a SHA pin: a moved tag would run new code with
  the subscription token. Cost: no automatic fixes; bump the SHA by hand (no Dependabot here).

**Consequences / residuals:**
- Each non-draft push to a same-repo PR spends the owner's Claude subscription usage (the
  docs: with an OAuth token "runs use your Claude subscription instead of API billing") and
  GitHub Actions minutes. The concurrency group cancels superseded runs; 20-minute timeout.
- Fork PRs get NO automated review; review those by hand.
- `--edit-last` edits the newest comment by `github-actions[bot]` on the PR. If another
  workflow ever comments as that bot, switch the summary to a marker-based lookup.
- The token is tied to the person who ran `claude setup-token`; it expires/revokes with that
  account, at which point the check goes red with an auth error.
- The allowlist and prompt live in the workflow file, and `pull_request` runs the PR's own
  copy of it: anyone with write access can loosen them in a PR. The hard bounds are the
  write-access gate and what a branch author could already do with the repo; the tool list
  guards against a misbehaving reviewer, not a malicious collaborator.
- Inline comments are de-duplicated across pushes by the prompt (against the previous
  summary), not by a mechanism; expect the occasional repeat.
- The review is advisory and by-inspection (it cannot run tests). It does not replace CI or
  the adversarial review pass in CLAUDE.md #8.

### ADR-065: Request-access sign-up — verified-identity requests, signed one-click operator approval (2026-12-09)

**Context:**
- `SIGNUP_MODE=invite` meant the operator had to pre-add every email by CLI; a stranger who
  signed in hit a dead-end page (GH #165). The gate must stay; only the pre-adding should go.
- The operator approves from a phone, from an email, with no Firebase session. Until now
  every user-facing route required `get_current_user`, and the app could not send email.
- Deploys do not run migrations, and the ADR-058 guard refuses a revision whose migration
  head is ahead of the DB — so a migration PR is migrate-BEFORE-merge, and `--set-secrets`
  both fails a deploy on a missing secret and removes any secret not in its list.

**Decision:**
- **New `access_requests` table only** (no FK to `users`, `users` untouched): one row per
  verified email; `status` pending → approved|declined exactly once, written by one
  conditional UPDATE (`access/service.decide`). Missing table → 503, never 500.
- **Requester routes** `GET/POST /api/access-request` use a new dependency,
  `auth.get_verified_identity` (verified token + `email_verified is True`; never touches
  `users`, never sets the user context). The email is never accepted from the client.
- **Decision routes** `GET/POST /api/access-request/decision` are authorised by a stdlib
  HMAC-SHA256 token `v1.<request id>.<approve|decline>.<expiry>.<sig>` (7 days,
  domain-separated, constant-time compare). GET renders a confirm page and never mutates;
  the POST carries only the token and takes request id + action from inside it.
- **Approval** inserts `users(email, firebase_uid, display_name="First Last")` from the
  request row itself, `ON CONFLICT DO NOTHING`; an email/uid owned by a *different* account
  rolls the decision back (stays pending) instead of reporting a false approval.
- **Mail**: stdlib `smtplib.SMTP_SSL` to Gmail with an app password, sent INSIDE the
  request on a dedicated 2-thread pool with a bounded wait — not a post-response background
  task, because Cloud Run throttles CPU after the response. Stored before sending; a send
  failure never fails the submit or the decision.
- **Abuse limits**: name allowlist (no characters that can form a header, link, or markup),
  one request per email, 24 h per-request notice cooldown, 20 notices per rolling 24 h
  (the same `last_notified_at` column serves both; count+claim under a pg advisory lock).
  A notice that definitely failed releases its slot; a failed send pauses mail for 5 min per
  process; the requester's status check sends the notice for a never-notified pending request.
- `librarian user invite` also closes a pending request from the same address, so a later
  revocation cannot be undone by that request's still-valid Approve link.
- **Requester responses are status-only** (`none|pending|approved`) — no names or dates —
  and **Declined** reads as `pending`; no decline email.
  A decline is final for the link path; `librarian user invite` is the explicit override.
- **Operator CLI** `librarian access list|approve|decline` calls the same `decide`.
- **Config is opt-in and fail-closed.** Plain env (`APP_BASE_URL`, `SMTP_USERNAME`,
  `ACCESS_REQUEST_NOTIFY_TO`) is always set by deploy.yml; the two secrets
  (`SMTP_PASSWORD`, `ACCESS_REQUEST_SIGNING_SECRET`) are appended to `--set-secrets` only
  when the repo Variable `ACCESS_REQUEST_SECRETS == 'enabled'`. Anything missing → requests
  are stored, no mail, links answer 503.

**Alternatives Considered:**
- Add `first_name`/`status` columns to `users` -> rejected: a pending stranger would be a
  `users` row (every existing query would need a status filter), and altering `users`
  risks every signed-in user during the migrate/deploy window.
- Document a one-time `gcloud run services update --update-secrets` -> rejected after
  reading the gcloud reference: the workflow's `--set-secrets` "removes all existing secrets
  first", so the next deploy would silently switch the feature off.
- Reference the secrets unconditionally in deploy.yml -> rejected: breaks every deploy until
  the operator has created them.
- Token in the URL fragment (never sent to the server, so never logged) -> rejected for now:
  needs script on the decision page and a second round-trip; the logged-token residual is
  bounded (below).
- FastAPI `BackgroundTasks` for mail -> rejected: runs after the response, where Cloud Run
  may give the instance no CPU.
- Create the user with `firebase_uid` NULL and let claim-by-email link it -> rejected: the
  request already holds the verified uid, and binding it is strictly tighter than leaving a
  claimable invite.
- Open signup, captcha, an admin UI, per-IP rate limiting -> out of scope (#165).

**Consequences / residuals:**
- First unauthenticated mutating user route, and NOT sign-in gated: whoever holds a link
  can confirm it. Its whole authority is the signing secret: a notice email (or a forwarded
  copy) is a 7-day bearer credential for that ONE request; rotate the secret to kill
  outstanding links (runbook §8). The notice footer and the confirm page say so. Notices go
  to a single address (the Shelfwright mailbox); a multi-recipient list was built and
  withdrawn at the owner's request (2026-12-09) — fewer mailboxes holding the credential.
- The token rides in the query string, so it appears in Cloud Run / uvicorn request logs
  (project IAM members only). App logs carry a 12-hex fingerprint, never the token.
- A never-notified request (failed send, daily cap, mail off) is retried only when its
  requester's page next checks status — there is no timer. A send whose outcome is unknown
  (caller's 15 s wait expired) keeps its slot and is not retried. Every notice and
  `librarian access list` report the backlog.
- Only a pending request can trigger an inline send, so response TIME can differ between
  pending and declined in two windows (never-notified status check; re-submit after 24 h).
- The notify advisory lock is blocking with no timeout (two short statements inside it).
- If a requester's Firebase uid changes between request and approval-time sign-in, the
  approved account (bound to the old uid) 403s — the existing "Account recovery" procedure
  applies. A re-submit while still pending refreshes the uid.
- No per-IP/per-account rate limit on the requester routes; one stored row per verified
  Google account.
- In-flight mail caps are per process (max-instances=2), not global.
- The migration (`d4e5f6a7b8c9`) must be applied BEFORE merge (ADR-058), and re-pointed if
  another migration lands on main first. Runbook: `docs/runbooks/request-access-rollout.md`.

**Addendum 2026-12-10 — sender moved from Gmail to Resend's SMTP relay:**
- **Why:** the feature shipped dormant because the Gmail app password could not be created
  for a week. The owner chose to send from the app's own domain through Resend (free tier)
  instead, permanently. Mail is now `Shelfwright <access@shelfwright.app>` via
  `smtp.resend.com:465` (implicit TLS, so `smtplib.SMTP_SSL` and every send-path guarantee
  above are unchanged; STARTTLS was not added). Login is the fixed name `resend`; the
  password is a Resend API key in the same secret (`librarian-smtp-password`).
- **Sender is its own setting.** A relay's login name is not an address, so
  `ACCESS_REQUEST_MAIL_FROM` (validated by `clean_email`, like every other address) is the
  header From, the envelope sender and the Message-ID domain. Unset, it falls back to
  `SMTP_USERNAME` only when that is itself a valid address — the Gmail configuration keeps
  working untouched. Set but malformed, or absent with a relay login → mail is "not
  configured" (requests stored, nothing sent). The `smtp.gmail.com` host default now
  applies only to an address-shaped login, so a missing `SMTP_HOST` cannot offer the relay
  key to Gmail.
- **Reply-To on the "you're in" email = `ACCESS_REQUEST_NOTIFY_TO`.** Nothing receives
  mail at `access@shelfwright.app`, and a new user's reply should reach the operator.
  Reused rather than given its own setting: it is by definition the mailbox the operator
  reads, already validated, and a second copy of the same address could only drift. The
  operator notice gets NO Reply-To: its only useful target would be the requester, which
  would put a requester-supplied value in a header; the address is in the body.
- **Alternatives:** Resend's HTTP API or SDK -> rejected: a new dependency and a second
  send path for two plain-text emails, when the relay needs only configuration. A sending
  subdomain (Resend's reputation advice) -> not taken at this volume; the address would
  have to be `access@<subdomain>`. Wait for the Gmail app password -> rejected by the owner.
- **New residuals:** delivery now depends on DNS records on shelfwright.app (DKIM + the
  `send` Return-Path SPF/MX) and on a third-party account; message content (including the
  signed decision links) transits and may be retained by Resend; the free tier's 100/day
  and 3,000/month quotas sit above the 20-notices/day cap but are not enforced by the app.
  Not verified against a live relay in this change (no account exists yet): that Resend
  accepts the explicit envelope sender, and how a quota refusal surfaces over SMTP — both
  are caught by runbook §6, and any refusal is a failed send (stored request, 5-min pause).

### ADR-066: One committed `uv.lock` is the only dependency set any automated path installs (2026-12-09)

**Context:**
- Nothing committed pinned versions. lint.yml, deploy.yml's test gate, the prod image
  (`Dockerfile.api`) and the dev image each resolved fresh from `>=` ranges, so a third-party
  release could change CI and prod with no commit of ours (bugs.md 2026-12-09: `mcp` 2.0 broke
  CI and blocked deploys for an unknown period; pandas 3, starlette 1.x and fastapi 0.166 had
  already drifted in silently).
- CI and the prod image also resolved *independently* (and prod without the extras), so "CI is
  green" never proved anything about the set the image actually shipped.

**Decision:**
- `uv.lock` (universal, generated by `uv lock` from `pyproject.toml`, extras included) is
  committed. `pyproject.toml` ranges remain as statements of intent and known-bad caps
  (`mcp<3`, `sqlalchemy<2.1`); the lock decides what is installed.
- CI (lint.yml) and the deploy gate (deploy.yml): `astral-sh/setup-uv` (SHA-pinned, exact uv
  version), `uv lock --check`, then `uv sync --locked --extra dev --extra claude`. Both fail
  if the lock is stale against `pyproject.toml`. `.venv/bin` is put on `PATH` so the
  `pre-commit` / `pytest` steps and the marker selection are unchanged.
- Prod image: a `py-build` stage runs `uv sync --locked --no-dev --no-editable` (no extras)
  into `/app/.venv` and the runtime stage copies only that venv — no uv, pip-resolve or source
  tree in the final image. `UV_COMPILE_BYTECODE=1` keeps pip's install-time byte-compilation
  (the runtime sets `PYTHONDONTWRITEBYTECODE`, so otherwise every cold start would compile).
- Dev image: `uv export --locked` to a hash-pinned requirements file, `uv pip install
  --system --require-hashes -r` it, then `uv pip install --system --no-deps -e .`. System install kept because compose bind-mounts the workspace over `/app`.
- `.github/workflows/images.yml` builds BOTH images on any PR that changes an input to them
  (`pyproject.toml`, `uv.lock`, either Dockerfile, `.dockerignore`, the frontend package
  files) and runs deploy.yml's in-runner smoke against the prod image. Otherwise the prod
  image's install path would first execute after merge and the dev image's never in CI.
- deploy.yml's `paths:` now includes `uv.lock`, so a lock-only upgrade redeploys.
- `.python-version` = 3.11 so a local `uv sync` uses the interpreter line CI and prod run.
- `test/unit/test_dependency_lock_wiring.py` probes the rule itself (every path installs the
  lock, no `pip install`, one uv version in all four files, deploy triggers on the lock).
- Bundled drift triage: removed the never-imported `fastmcp` dependency; raised the
  `firebase-admin` floor to 7 (see residuals); fixed the pandas ragged-rows deprecation in
  `split_authors`, made `pandas.errors.Pandas4Warning` an error in the pytest policy, and
  raised the pandas floor to 3.0 to match (the resolved version, 3.1.2, did not change).

**How to upgrade (the only way versions change):**
- One package: `uv lock --upgrade-package <name>`; everything: `uv lock --upgrade`.
  New/changed requirement: edit `pyproject.toml`, then `uv lock`.
- Then `uv sync --locked --extra dev --extra claude`, run the suite, and commit
  `pyproject.toml` + `uv.lock` together. Read the `uv.lock` diff for *unrelated* packages
  moving — that is the review artifact.
- Bumping uv itself: change the version in lint.yml, deploy.yml, Dockerfile.api and Dockerfile
  together (the wiring test enforces agreement).

**Alternatives Considered:**
- `uv export` to a `requirements.txt` and keep `pip install -r` everywhere -> rejected: a
  second generated artifact that can itself go stale, and pip stays in the prod path. Used
  only in the dev image, where it is generated inside the build from the lock.
- `pip-tools` / `pip freeze` constraints -> rejected: per-platform, and the owner already
  uses uv locally (user-level tooling rule).
- Tight `==` pins in `pyproject.toml` -> rejected: does not pin transitives (the firebase-admin
  backtrack below was a transitive effect).
- `--frozen` instead of `--locked` in Docker -> rejected: `--frozen` installs a stale lock
  without complaint; `--locked` makes the image build a second staleness gate.
- Automated upgrade PRs (Dependabot/Renovate `uv` ecosystem) -> deferred, proposed in the PR.

**Consequences / residuals:**
- Versions now move only when someone relocks. Nothing upgrades on its own, including
  security fixes — until an update bot or a relock habit exists, staleness is the new risk.
- Not locked: the build backend (`hatchling`, resolved at build time by uv's build isolation),
  base images (`python:3.11-slim`, `node:22-slim` by tag, not digest), apt packages, the
  `claude` CLI in the dev image, and pre-commit hook environments (pinned by `rev` in
  `.pre-commit-config.yaml`, separately from the lock). The frontend already uses `npm ci`.
- The lock is universal, so it forks by Python version: e.g. numpy is 2.4.6 on 3.11 and newer
  on 3.12+. CI and prod are 3.11; a local venv on another Python is a different set.
- `firebase-admin>=7` exists because 7.x pins `httpx==0.28.1`; with the old `>=6.5` floor and
  `fastmcp` gone, the resolver took httpx 0.29 and backtracked firebase-admin to 6.8.0. The
  consequence is that httpx stays at 0.28.1 until firebase-admin relaxes its pin.
- The `Pandas4Warning` filter names a class pandas 2.x does not define, and pytest resolves
  it at startup — hence the `pandas>=3.0` floor (probed by the wiring test). Whether pandas 4
  keeps the class is unknown; revisit the filter on the pandas 4 relock.
- `images.yml` is path-filtered, so a `src/`-only PR does not build the prod image; for those
  the image is still first built by deploy.yml (whose in-runner smoke runs before any push).
- Known deferred drift (follow-up issues, not fixed here): google-adk's `SequentialAgent`
  deprecation (`agents/pipeline.py`), and no dedicated compatibility pass was done for
  starlette 1.x / fastapi 0.166 beyond the green suite and the image smoke test.
- deploy.yml only runs on `main`, so its edited steps first execute on the merge of this
  change. A failure there happens before the image push; prod stays on the previous revision.

### ADR-067: Monitoring as repo-defined alert policies, deploy auto-rollback, min-instances stays 0 (2026-12-09)

**Context:**
- The only alert was the $25 budget email (GH #114, 2026-07-02 scaling review). The 2026-06 OOM
  storm was found by symptom. Deploys go straight to 100% of traffic and a failed post-deploy
  smoke left the broken revision serving with a red job and no rollback. There was no written
  rollback or restore procedure. Request-access sign-up (ADR-065) now lets strangers arrive.
- Cold start is about 17 s (observed 2026-12-09) with scale-to-zero.

**Decision:**
- **Alert policies are files.** `infra/monitoring/policies/<key>.json`, one per alert, applied by
  `infra/10-monitoring.sh` with `gcloud monitoring policies create|update --policy-from-file`. The
  script is idempotent: it finds the email channel by address, the uptime check by display name and
  each policy by its `policy_key` user label, and updates in place. It plans before it mutates
  (refuses when two policies share a key; aborts when a lookup fails rather than assuming "nothing
  exists"). `--dry-run` reads and prints; `--render-only` needs no gcloud. The alert address is an
  operator-supplied `ALERT_EMAIL`, never in the repo.
- **What is watched** (thresholds and the Google page each metric type was read from are in
  `docs/runbooks/monitoring-alerts.md`): uptime on `https://shelfwright.app/health` (2+ regions,
  10 min) and certificate expiry; Cloud Run 5xx ratio > 10% AND > 10 in 5 min; p99 memory
  utilization > 90% for 5 min; log-match on instance-terminated and on revision-failed-to-start;
  Cloud Tasks depth > 500 for 15 min and > 20 non-ok attempts in 10 min; Cloud SQL disk > 80%,
  backends > 20, CPU > 90% for 15 min.
- **Thresholds are sized for a near-idle service.** Ratios never stand alone (one failed request on
  an idle service is 100%), and the count floors sit above what the designed behaviour produces: the
  enrich worker answers 503 on purpose to request a retry, at most 8 per book (no backoff is
  configured on the queue, so the floors are above 8 and above 16 rather than relying on spacing).
- **deploy.yml auto-rollback.** Record the revision serving 100% before the deploy; after a
  successful deploy run `update-traffic --to-latest`; if the live smoke then fails (three attempts
  per probe), route 100% back to the recorded revision, probe `/health` on it, and keep the job red. `--to-latest` exists
  because Cloud Run keeps a traffic pin across later deploys: without it the deploy after any
  rollback would get no traffic while its smoke passed against the old revision.
- **min-instances stays 0**, now pinned explicitly in deploy.yml (`--min-instances=0`) so the
  choice is visible and cannot drift. Published us-central1 prices, request-based billing
  (<https://cloud.google.com/run/pricing>, read 2026-12-09): an idle minimum instance is billed
  $0.0000025 per vCPU-second and $0.0000025 per GiB-second. At 1 vCPU / 2 GiB over a 730-hour month
  (2,628,000 s) that is $6.57 + $13.14 = **$19.71/month** for `min-instances=1`. The free tier
  (180,000 vCPU-s + 360,000 GiB-s + 2M requests, applied as a spend credit worth at most $5.22) is
  shared with the existing usage, so the realistic addition is $14.50-$19.71 on top of the current
  ~$12-16, i.e. $27-36 against a $25 budget. (The issue's "$8-15" estimate predates the move from
  512Mi to 2Gi; memory is two thirds of the idle price.) Instance-based billing would be $57.82.
- What makes 0 acceptable: the uptime check probes `/health` from six regions every five minutes,
  and Cloud Run keeps an idle instance for up to 15 minutes
  (<https://cloud.google.com/run/docs/about-instance-autoscaling>), so in practice an instance is
  warm most of the time at no charge (idle instances that are not minimum instances are not
  billed). Users then meet the 17 s start mainly right after a deploy or an instance recycle.

**Alternatives considered:**
- Terraform for monitoring -> rejected for now: the rest of `infra/` is numbered bash; one
  more script matches it, and the policy files are already declarative.
- PromQL/MQL conditions for the ratio -> rejected: the filter form with `denominatorFilter` is
  what the JSON reference documents and can be checked structurally offline.
- Deploy with `--no-traffic --tag`, smoke the tagged URL, then promote (the issue's "poor-man's
  canary") -> deferred: strictly better (a failed smoke never touches users) but it changes the
  smoke's target host and token audience and could not be exercised without deploying. The
  auto-rollback gets most of the benefit with three small steps.
- `min-instances=1` -> rejected at the current budget; revisit when the budget is raised for the
  paid tier, or if cold starts show up in user reports despite the warm-keeping probes.
- Gating `/health/db` for the uptime check (IAM/OIDC) -> not done; the `sql-*` alerts and 5xx cover
  the database.

**Consequences / residuals:**
- **Nothing here has been applied.** The policies were validated structurally and the script
  against a stub `gcloud`; the Monitoring API is the only validator of filters and metric names,
  and the two log-match filters use bare-text search because Google documents the message texts but
  not the log field that carries them. First apply = `--dry-run`, then apply, then the checks in
  the runbook's section 3.
- The warm-keeping effect of the uptime check is a side effect, not a guarantee: Cloud Run may
  reclaim an idle instance at any time, and the probes therefore rarely exercise a cold start.
- The auto-rollback first executes on the first deploy after merge (deploy.yml only runs on
  `main`). Its jq expression is covered by a unit test that runs where jq is installed (CI). It
  does not undo migrations, and it cannot catch a release that passes the smoke but is broken for
  users - the alerts are the backstop there.
- After any rollback traffic is pinned until the next deploy; a merge that deploys while rolled
  back puts `main` in front of users again (runbook: revert first or disable the workflow).
- Auto-rollback limits, each named in `docs/runbooks/rollback.md` section 4: no target when
  traffic was split or the lookup failed (it refuses rather than guesses); the rollback command
  itself can fail; the target is probed only after traffic moved; a failure between deploy and
  smoke (traffic routing, token mint) leaves an unverified revision serving and is reported, not
  rolled back; three attempts per probe let a flaky revision pass; a re-run after a rollback
  briefly serves the failed revision again. The step's script is executed against stub
  gcloud/curl for each outcome; the real commands first run on merge, on a deploy whose
  application code is unchanged.
- There is no restart or crash metric for Cloud Run services and no oldest-task-age metric for
  Cloud Tasks; log matches and queue depth stand in.
- Alert policies are free until at least 2027-09-01; then about $0.35 per metric condition per
  month (ten conditions here).
- Rollback and restore have not been rehearsed (`docs/runbooks/rollback.md` section 6).

### ADR-068: Get-or-create under concurrency — adopt the winner; database errors are never "degraded" (2026-12-09)

**Context:**
- GH #137. `TropeManager.standardize_trope` / `get_or_create_fallback_trope` and
  `StyleManager.standardize_style` did lookup-then-insert with no guard. For tropes the loser
  hit `tropes.name` and, because `_safe_standardize` swallowed the error, lost its whole
  transaction behind an "embedding failed" warning (bugs.md 2026-12-09). For styles there is no
  unique constraint, so both racers committed and the catalog got duplicate rows.
- #95 (ADR-060) established `insert_or_requery` for authors/narrators/editions. This ADR
  extends that rule to the remaining catalog vocabularies and records two rules it implied
  but did not state.

**Decision:**
- **Constraint exists → SAVEPOINT + re-query.** Tropes go through `insert_or_requery`; the
  loser returns the winner's row and its transaction continues. Chosen over
  `INSERT … ON CONFLICT DO NOTHING` because it is the pattern already in the codebase, works
  through the ORM (the embedding column and defaults need no hand-written statement), and
  runs unchanged against mocked sessions in the unit suite.
- **No constraint → advisory lock + re-check.** `advisory_xact_lock(session, namespace, key)`
  in `db/get_or_create.py`; styles use namespace 137 and key `<category>|<name>`, taken only
  on the create branch (a hit pays nothing). Two-int4 form so the keyspace is disjoint from
  `enrich_fast`'s single-bigint works lock. Postgres-only, guarded on the bind's dialect.
- **Create-locks are taken in sorted order.** A new trope's index entry and a style's advisory
  lock are both held until the transaction ends. `persist_enriched_work` therefore creates
  tropes and styles in sorted-name order within each lock class (author styles, work styles,
  narrator styles — resolved in one pass across all narrators — then tropes), and the
  classes always run in the same sequence. That removes the cycles between these
  create-locks; it does not make persist deadlock-free (see residuals).
- **`_safe_standardize` re-raises `SQLAlchemyError`.** Its job is to skip one item when the
  embedding API fails. After a server-side database error outside a savepoint the transaction
  is already aborted; continuing
  is not possible and pretending otherwise hides the cause.

**Alternatives Considered:**
- Unique constraint on `styles (category, name)` → rejected for this PR: prod may already hold
  duplicates, so the migration needs a dedup gate (plan → report → apply, run against the
  pre-migration schema) first. It remains the durable fix; the lock is the guard until then.
- One global "vocabulary creation" lock (would also close the near-duplicate race below) →
  rejected: it is held until commit, so it would serialize every enrichment's write
  transaction behind any one that is slow (e.g. an in-session embed after a warm failure).

**Consequences / residuals (not solved here):**
- **Near-duplicate tropes/styles under different names.** Two workers can each run the 0.85
  similarity check, find nothing, and create "Found Family" and "Found-Family Trope". Exact
  names are now safe; semantic uniqueness is not.
- **Existing duplicate styles** stay until an operator merge. `standardize_style` picks
  whichever duplicate the database returns first, as before.
- **The style lock only covers writers that call `standardize_style`.** Raw SQL or a future
  writer that inserts styles directly is unguarded until the constraint exists.
- **Deadlock is still possible outside the sorted create-locks**: authors/narrators are
  inserted in scout order (#95); `standardize_trope`'s description backfill UPDATEs an
  existing trope row, and the row a semantic match lands on is unrelated to the sorted raw
  name; the Dagster `vectorized_tropes` asset and the `fallback_repair` apply each write many
  rows in one transaction, in their own order. Postgres detects a deadlock and aborts one
  side; that error now propagates and the task retries.
- **`_safe_standardize` also re-raises the database errors that did NOT abort the
  transaction** (one the trope savepoint contained; a client-side unadaptable parameter). A
  malformed scout value that reaches a query therefore fails the persist on every retry
  instead of being skipped, so scout values are validated before use (`_iter_style_items`,
  `_valid_tropes`). A new call site that skips that validation re-opens the hole.
- **A blocked loser holds a pooled connection** until the winner's transaction ends. That is
  milliseconds when embeddings are warm (#123) and as long as an in-session embed otherwise.
  The Dagster asset's single long transaction can block live workers on a shared new name
  for its whole run.
- `etl/trope_backfill._get_or_create_trope` (operator tool) keeps the bare insert: a race
  there fails the whole apply loudly. `etl/fallback_repair`'s apply calls
  `get_or_create_fallback_trope`, so it changed with this ADR: it now adopts a concurrently
  created exact-name slug trope instead of aborting. That is the row its plan wanted, but the
  two operator tools are no longer consistent with each other.

### ADR-069: A suggestion's justification is about one book — stated in the tool, bounded by the tool; the one-shot Critic returns structured picks (2026-12-10)

**Context:**
- GH #128: Picks cards showed the whole chat reply (three books' pitches) as each book's
  "why" (bugs.md 2026-12-10).
- `log_suggestion` stored whatever text the caller passed. Nothing the model reads — tool
  description or Librarian prompt, on either backend — said what a justification is or that
  each book needs its own call.
- The one-shot pipeline (ADR-040) logged `candidate_ids[0]` with the Critic's full prose. The
  Critic's output was prose only, so the pipeline had no way to know which book it led with.

**Decision:**
- **The contract lives in `log_suggestion`'s docstring**: one call per recommended book; the
  justification is one or two sentences about that book only. ADK builds its tool description
  from the docstring and the Claude tool table now reads the same docstring
  (`inspect.getdoc`), so the two backends share one text. Both Librarian prompts repeat it
  (parity-tested).
- **The tool bounds what it stores**: `MAX_JUSTIFICATION_CHARS = 500`. Longer text stores
  NULL — not a truncated prefix, which would be the first book's pitch on some other book's
  card — and the reply tells the model to call again with a short one. The pick itself is
  always logged. A repeat call fills an empty justification on the active pick and never
  overwrites an existing one.
- **The one-shot Critic returns a `CriticVerdict`** (`recommendation` text plus
  `picks: [{work_id, justification}]`): `output_schema` on ADK (function tools + schema, as
  the Analyst does), JSON-as-text on Claude. The Logger step logs every pick with its own
  rationale and publishes `state["recommendation"]`. Without structured picks **nothing is
  logged**: on Claude a prose answer is still returned as the reply; on ADK the framework
  validates the Critic's output against the schema, so prose does not reach the Logger (see
  residuals). The chat mesh's Critic is unchanged (prose to the Librarian, which is the only
  writer there — SEC-002).

**Alternatives Considered:**
- Trim or split stored text after the fact (first sentence, text near the title) → rejected:
  guesses at attribution, and the first sentence of a three-book reply is usually about a
  different book.
- Reject the whole `log_suggestion` call when the justification is too long → rejected: if the
  model does not retry, the user loses the pick, which matters more than its caption.
- Keep logging `candidate_ids[0]` without a justification in the one-shot path → rejected: it
  can be a book the Critic never recommended.

**Consequences / residuals:**
- **The length bound is a backstop, not a proof.** A short text that names two titles passes.
  Whether models follow the contract was not measured: no live Gemini or Claude run was made
  for this change. Check a few new rows after deploy.
- A refused justification leaves the card without a "why" unless the model retries.
- One-shot runs (CLI `--once`) log nothing when the Critic ignores the JSON shape; before, they
  always logged one row. The structured-output Critic prompt was not run live on either backend.
- **On ADK, a Critic reply that is not valid JSON fails the one-shot run** (ADK's
  `validate_schema` raises; read in the installed 2.14.1 source, not triggered). Before this
  change any text was accepted. The Analyst step has had the same exposure since ADR-040.
  Schema fields carry defaults so a missing field does not raise.
- Rows written before this change keep their text; see the PR for the proposed repair.

### ADR-070: The To Read list is its own table; `suggestions` becomes the pitch log (2026-12-10)

**Context:**
- GH #160 / #129, spec `docs/superpowers/specs/2026-12-10-to-read-list-design.md`. The Picks
  tab showed every book the Librarian recommended. The owner wants a list that holds only books
  someone chose to keep, with a "Reading now" state, and wants the Librarian to remember what it
  pitched without showing it.
- `suggestions.status = 'Suggested'` meant three things at once: shown on Picks, excluded from
  candidate search, and the input to `get_unacted_suggestions`.
- `reading_history.date_completed` is NOT NULL and part of a unique index, so history has no
  way to hold a book in progress.

**Decision:**
- **Storage B (chosen by the owner): a new `to_read` table** owns list membership and the
  reading state (`saved | reading | finished | removed`; source `chat | reader | import`).
  `suggestions` is left as it is and becomes the pitch log in the next PR. At most one ACTIVE
  row per (user, work): partial unique `uq_to_read_active`.
- **"Reading" is a state on the `to_read` row**, not a nullable `date_completed`. History shows
  in-progress books by reading them from `to_read`.
- **`toread/service.py` is the only writer.** Every save path (API by work id, API by title
  and author, the import worker, the Librarian's `log_suggestion`) calls `service.save`; a unit
  test fails if any other module constructs a `ToRead`. Transitions are user-scoped,
  row-locked (`SELECT … FOR UPDATE`) and bump `updated_at`. None writes `reading_history`.
- **Finishing is `add_read_event`**: it moves the reader's active entry to `finished` in the
  same transaction as the history row, on the already-logged branch too. So every history
  write (Add a book, both chat tools, the import worker, the new `/finish` route) takes the
  book off the list.
- **`/remove` keeps the row** as `removed` (Undo restores it; `started_at` is kept so it
  returns to the state it left).
- **One migration for three PRs** (`e5f6a7b8c9d0`): `to_read`, plus nullable
  `suggestions.turn_id / because_tropes / because_title / verdict_at / turn_position` and
  `messages.turn_id`, unused until #163 and #68. It copies each 'Suggested' suggestion to
  `to_read` and updates or deletes nothing.
- **Candidate exclusion** is one helper used by both search paths: 'Suggested' suggestions
  UNION the active To Read entries.
- **Two transitional writes** keep today's behavior until #163 lands, and are deleted by it:
  1. `log_suggestion` also saves the book to the list (one marked block in `mcp/server.py`).
  2. Remove also sets the reader's 'Suggested' pick for that work to 'Removed', so the book
     is free for search again, and Undo reverses it (`_transitional_mark_removed` /
     `_transitional_unmark_removed` in `toread/service.py`). Tests for both have
     `transitional` in their names.
- **Works-merge** (`etl/dedup_backfill.py`) repoints or drops `to_read` rows by the
  suggestions rule, reports each affected id tagged with its operation, and refuses on drift.

**Alternatives Considered:**
- Stretch `suggestions` with more statuses and a source column (Storage A) → rejected by the
  owner: every status filter hardened in #125 would have to be re-derived, and reader-added
  books would be "suggestions".
- Nullable `reading_history.date_completed` for in-progress books → rejected: touches the
  unique index and every reader of history.
- Delete the row on Remove → rejected: no Undo, and the pitch-to-read chain is lost.

**Consequences / residuals:**
- Two tables must agree when a book is saved or undone. They are written in one transaction;
  the transitional writes are the only place one table's status is derived from the other.
- **Migrated import entries carry no `suggestion_id`** (the spec's rule), but their original
  'Suggested' row still exists. Remove therefore looks the pick up by (user, work) and
  records the link, otherwise the book would stay excluded from search with no way to free it.
  This is wider than the plan's "if `suggestion_id` points at a 'Suggested' suggestion".
- **Migrate-before-merge window (ADR-058):** between the migration and the deploy the old code
  serves and does not know `to_read`. A pick filed then is not on the list; a pick resolved
  then stays on it. `docs/runbooks/to-read-rollout.md` §5 measures it; the repair is manual
  and was not built.
- `update_suggestion_status` with 'Accepted' or 'Already Read' leaves the list alone (the
  prompts only use 'Dismissed' and 'Removed', which take the book off it).
- New imports of a to-read shelf no longer create suggestions, so `get_unacted_suggestions`
  (still reading `suggestions` until #163) does not return them.
- On a works-merge collision the loser's active entry is dropped even when it is the one in
  `reading`; the survivor's entry wins as it is.
- A finished book cannot be un-finished from the UI (the mock-up showed an Undo on that line;
  no route restores a `finished` entry). The trace line links to History instead.
- "Future" is judged against the UTC date plus one day, so a reader east of UTC can log
  "finished today". A date one day ahead of the server is therefore accepted.
- **Lock order is entry, then pick.** Remove locks the `to_read` row and then writes the pick
  (the transitional write); `add_read_event` therefore calls `mark_finished` (which locks the
  row) before `_resolve_active_pick`. The opposite order could deadlock the two. This was found
  by reading, in the adversarial pass; no test drives the interleaving itself, only the order
  and the lock. It stops mattering when #163 removes the transitional write.
- `/finish` reads the entry, logs the read and reloads the entry in three transactions. If the
  entry is removed in between (another tab, the Librarian), the read is still logged and the
  response shows the entry as `removed`. Nothing is lost.
- A first visit to the tab marks nothing as New (otherwise every book carried over from Picks
  would be flagged at once on rollout day).
- The migration sets `lock_timeout = 5s`: on a busy table it fails whole and is rerun, rather
  than queueing readers behind its ALTERs.
- Prod behavior was not exercised: no migration was run against prod and no live model call
  was made for this change.

### ADR-071: Pitch memory — the Librarian presents instead of filing; one service owns the exclusion rule; a per-turn id ties book rows to a reply (2026-12-10)

**Context:**
- GH #163 (completes #160), spec `docs/superpowers/specs/2026-12-10-to-read-list-design.md`
  Delivery item 2, plan `docs/superpowers/plans/2026-12-10-to-read-list-pr2.md`. Builds on
  ADR-070, whose two transitional writes this removes.
- Until now the Librarian filed every book it recommended (`log_suggestion`), and
  `Dismissed` was read by no retrieval code: dismissing a book freed it to be offered again.
- The mesh is rebuilt every turn from text-only history, so the Librarian never sees its
  own earlier tool calls and has no work ids for books pitched in previous turns.
- The SSE generator runs after the endpoint returns, so nothing the endpoint sets in a
  context variable reaches the tools.

**Decision:**
- **`pitches/service.py` owns every rule about `suggestions` rows.** It writes only
  `Suggested`, `Dismissed` and `Cleared`. Both search paths
  (`search_internal_database` at the ranking source, and `candidates.py` through
  `mcp.server.get_excluded_work_ids`), the Librarian's tools and the API take their answer
  from it. `get_active_suggestion_work_ids` is gone (no alias: the name would be untrue).
- **Exclusion rule:** a work is held back when it is on the reader's list (saved or
  reading), when the reader's LATEST pitch row for it by `(suggested_at, id)` is `Dismissed`
  (no expiry), or when it has a `Suggested` row pitched within `PITCH_COOLDOWN_DAYS` (env,
  default 60, read per call, invalid or non-positive falls back to 60). Removing a book from
  the list is neutral and writes nothing to `suggestions`.
- **`Cleared`:** taking back a dismissal sets the row to `Suggested`, or to the inert
  `Cleared` when another `Suggested` row for the work exists (`uq_suggestions_active` allows
  one). The write runs in a savepoint, so a concurrent insert of such a row ends in `Cleared`
  rather than a 500. `toread.service.save` and `restore` call it (function-local import;
  `pitches` imports `toread`, never the reverse at import time), so Save, Add a book,
  `save_to_read`, an import and Undo-remove all clear a dismissal through one call site.
- **Row locks:** `dismiss`, `undismiss` and `clear_dismissal` lock the pitch rows they judge.
  A Save and a Not for me at the same moment serialize: Save clears the dismissal, or Not for
  me finds the book on the list and answers 409. Lock order everywhere: To Read entry, then
  pitch.
- **Tools.** `present_recommendations(picks)` replaces `log_suggestion` in chat: it records
  each pitch, refuses per pick (`cooldown`, `dismissed`, `unknown_work`, `invalid_work_id`,
  `too_many`) and never touches the list. `reader_asked: true` on a pick overrides a hold
  (and clears a dismissal). New: `recall_pitches`, `save_to_read`, `get_to_read_list`
  (replaces `get_unacted_suggestions`; renamed rather than keeping a name that describes the
  old meaning). `update_reading_status` accepts `reading` (never writes history; asks for a
  format when none is known). `update_suggestion_status` accepts only `Dismissed` and
  `Removed`; `Dismissed` on a listed book removes the entry and marks the pitch.
  `log_suggestion` stays for the one-shot pipelines only.
- **Same-turn exemption:** a pitch whose row carries the current `turn_id` is not inside its
  own cooldown, so a second `present_recommendations` call in one turn (the retry after a
  refused pick or a too-long justification) is not refused, adds no row and keeps the book's
  position. Amended 2026-12-23 (GH #293): a row this turn pitched again still carries the
  earlier reply's `turn_id` (see "A re-pitched book's row moves"), so the exemption also
  covers the pitch ids in the turn's `turn_context.pending_moves()`.
- **`turn_id` threading:** `api/main.chat` makes one `uuid4()` per turn. `chat/stream.py`
  enters `as_turn(conversation_id, turn_id)` in the same `with` as `as_user`, inside
  `drive()`: the only frame whose context the ADK run inherits (`make_async_tool`'s
  `asyncio.to_thread` copies it). `core/turn_context.get_turn()` never raises: the CLI and
  the Claude backend have no turn. The assistant message is stored with the id; the user
  message is not.
- **Book rows come from one query.** After the reply is stored, the stream asks
  `pitches.recommendations_for_turns` for that turn and emits a `recommendations` SSE event
  between `text` and `done` (only when non-empty). `/conversations/current` runs the same
  query over its messages' turn ids, so the live event and a reload cannot disagree, and a
  reload shows live state. A failure of that lookup is logged and costs only the rows.
- **The app note** (`chat/thread_note.py`) is built from the database before each turn (the
  conversation's latest 20 pitches with their outcome and a "changed since your last reply"
  marker, and their work ids) and prefixed in `_SyncOpener.asend` to what the agent
  receives. It is never a `messages` row, never returned to the client and never counted by
  `chat_turns_today`; the stored user message is byte-for-byte what was typed. It fails open
  to no note. Catalog text in it is flattened to one line, stripped of the note's own
  structural characters and cut to 120 characters.
- **API:** `POST /api/pitches/{id}/dismiss` (409 on a listed book) and `/undismiss`;
  `POST /api/to-read` takes a third shape, `{pitch_id}` (source `chat`, linked to the pitch).
  None calls a model, adds a message or writes history.
- **The note and the rows list a reply's books in the same order** (newest reply first,
  then `turn_position`), never by `suggested_at`: a turn can present in more than one call,
  and "save the third one" is resolved against the note while the reader looks at the rows.
- **One presenting call per reader at a time** (`pg_advisory_xact_lock`, namespace 163, key
  = user id): parallel calls in one turn would each read the same next position, and two
  tabs presenting overlapping books in opposite orders could deadlock on the pitch rows.
- **A history write that resolves a pitch to `Read` shows the row as "Finished"** even when
  the book was never on the list (a small addition to the plan's row-state table).

**Alternatives Considered:**
- Collect the turn's rows in a context-held list the tool appends to → rejected: the live
  event and the reload path would be two sources that can disagree.
- Seed the note as an extra history event → rejected: two user events in a row, and it would
  be stored state.
- Order "latest verdict" by `verdict_at` → not done: the design says `suggested_at`, and
  existing `Dismissed` rows have no `verdict_at`.
- `picks: list[dict]` → rejected: a typed model list gives Gemini named fields. The tool
  still accepts plain dicts, because the Claude path passes JSON through.

**Consequences / residuals:**
- **Presenting is a prompt rule.** If the Librarian recommends in prose without calling
  `present_recommendations`, no rows appear and no pitch is recorded.
- **`reader_asked` is set by the model.** A wrong `true` re-offers a held-back book.
  Amended 2026-12-29 (GH #392, owner: "check the reader's words before lifting a Not for
  me"): a wrong `true` no longer takes back a Not for me. On a book whose latest pitch row is
  `Dismissed` (and that is not on the To Read list: `pitches.dismissal_holds`, the rule
  `block_reason` reports as "dismissed"), the flag lifts the hold only when the reader's words
  name the book, by the check ADR-100 gives a recent read (`names_title` over `_reader_texts`,
  with the sibling titles and, for a title with a colon, its series names) and, for a book also
  held as a later volume, ADR-128's series-and-number (`names_volume`), applied to **only the
  message the reader just sent** (owner, 29 Dec 2026: "only the latest message";
  `mcp.server._dismissal_texts`, from `turn_context`, the same with or without a stored
  conversation; with no message in the context nothing names the book). A title written
  earlier, even while turning the book down, does not count, and the Librarian's words never
  do. The older holds (recent read, later volume) keep the conversation window
  (`_reader_texts`), so a dismissed recent read named three turns ago and sent with the flag
  now has its read hold lifted and its Not for me kept: refused as `dismissed`. Unnamed, the pick is refused as `dismissed`, nothing is written, and
  the message keeps the verdict and has the Librarian ask the reader to write the title ("You
  marked 'X' Not for me before. If you want it anyway, tell me its title."; a yes alone is
  refused again, by design), and, where the APP NOTE shows the book as marked Not for me, mention
  the Undo on its card. The hold is read with the latest pitch row locked `FOR UPDATE` and held
  until the transaction ends, so a Not for me given between the check and `clear_dismissal`
  waits and lands afterwards. When several holds apply, one refusal: `later_volume`, then
  `already_read` (whose message then adds that the reader also marked it Not for me), then
  `dismissed`. A cooldown alone is still lifted by the flag, and the other paths that take a
  dismissal back (Save, Add a book, an import, Undo) are unchanged.
  Limits, named: the word check is the second lock, behind the model setting the flag on that
  very book, and it reads no meaning. (a) A reader turning the book down by name names it ("Not
  X again", "Anything but X", "X, not for me", "Stop suggesting X"), and so does "something like
  X", but only in the very message the flag is set on (rare). (b) A title that is an ordinary
  word is named by ordinary prose ("Is it any good?" names "It"; "something to read at home"
  names "Home"; also "The Road", "Room", "Still Life"), likewise only in the latest message.
  (c) For a book also held as a later volume, its series and number lift the Not for me too
  (ADR-128, kept), and `CHAT_SERIES_ORDER` is on in production, so that path is live. (d) The
  `reader_asked` field description and the Librarian's instruction still say "named or
  described" (the field names the title condition for a recent read only), so a described ask
  for a Not for me book costs one refused call, two at most; it does not loop. That wording is
  left for the next instruction version (a pinned declaration). Unit tests pin (a) and (b) as
  known behaviour.
- **Never run against a live model in this PR.** The ADK declaration for
  `present_recommendations` uses a JSON-Schema `$ref` for the pick object (what google-adk
  2.14 emits for a Pydantic parameter; a unit test pins the shape). Gemini's documentation
  lists `$ref`/`$defs` as supported, but a rejected declaration would fail every chat turn,
  so the rollout runbook has a pre-merge smoke turn.
- **Orphan pitches still cool down.** Pitches written in a turn that then fails, or whose
  client disconnects, carry a `turn_id` no message has. They show no rows and are not in the
  note, but the books are held back for the cooldown. ~~A book re-presented (`reader_asked`)
  in such a turn also loses its row under the older reply.~~ Fixed 2026-12-23 (GH #293): it
  keeps its row under the older reply; see the next item.
- **A re-pitched book's row moves** to the newer reply on reload (one row per user and work).
  Amended 2026-12-23 (GH #293): it moves when the newer reply is STORED, not when the tool
  records the pitch. `record_pitch` writes `turn_id`, `turn_position` and `conversation_id`
  on insert only. For a row that exists, the presenting tool notes the move the turn owes in
  `turn_context.pending_moves()` (`{pitch id: position}`, one dict per turn, alive only as
  long as the turn), and `transcript.append_message` makes it with
  `pitches.move_to_reply` in the transaction that stores the assistant message, under the
  reader's presenting lock. A row never moves unless the reply it moves to is stored, so a
  turn that fails, is cancelled or dies with the process leaves the card under the reply
  that showed it. The move runs in a savepoint: if it fails, it is logged and the reply is
  still stored (the card then stays under the older reply). No migration. This is not the
  "context-held list" rejected below: the dict holds where a row will go, never what is
  shown, and the live event and the reload still read the one query.
  - **The move never holds a reply back for long (PR #297 review).** Storing a reply took
    no lock before; the move takes the presenting lock and row locks, and a lock WAIT is not
    an error. On Postgres `move_to_reply` waits at most `MOVE_LOCK_TIMEOUT_MS` (2 s) per
    lock (`set_config('lock_timeout', ..., true)`); past it the statement fails with 55P03,
    the savepoint rolls the move and the setting back, and the reply is stored without the
    move. On success the transaction's earlier `lock_timeout` is put back, because SET LOCAL
    outlives a released savepoint. The manual lists "a table, index, row, or other database
    object" for `lock_timeout` and does not name advisory locks; that it cancels an advisory
    wait is pinned by `test_transcript_store.py` on Postgres 16, which prod also runs.
  - **The note is process-local and context-local.** The tool and the reply's write must
    share the turn's dict by reference (a context copied from the turn's frame does; ADK's
    tools run through `asyncio.to_thread`). `chat/backend.py` rule 4 states it for any
    backend, and `present_recommendations` logs a warning when it has a turn id and no
    note. A backend that hands the tool a COPY of the dict cannot be detected.
  - Residuals: (1) an accepted re-pitch in a turn that then fails still restarts the
    cooldown and replaces the pitch's justification and reasons, as before; the next turn's
    note marks that book "changed since your last reply" once. (2) The same failed turn,
    with `reader_asked` on a book the reader had dismissed, has already cleared the
    dismissal in the tool's own transaction: the earlier card then shows the book as
    undecided again, held back only by the cooldown. And the re-read mark is judged against
    the refreshed `suggested_at`, so the earlier card can gain a re-read mark. Both predate
    GH #293 and are visible now only because the card stays; they belong with the orphan
    residuals of #186. (3) With no turn (CLI, Claude backend) a re-pitch leaves the row
    where it is; before, it cleared the row's turn and took the card away. (4) Two turns in
    flight that both pitch the book again: the reply stored last carries the card. (5) The
    move goes by pitch id whatever the row's status is by then (a book dismissed while the
    turn ran moves as a dismissed row); a noted row that no longer matches is logged. (6) A
    presenting call whose body fails drops its own notes while it still holds the lock. One
    whose COMMIT fails drops them after the lock is gone: a parallel call of the same turn
    that pitched the same book in between relied on that note, and its card then stays
    under the older reply. (7) When the move is given up (timeout or any error), the reply
    names the book and the live event and the reload show its card under the older reply.
    (8) Cards lost before this fix are not repaired: a row under a turn with no stored
    reply cannot be told apart, structurally, from a #186 orphan that never had a card.
    (9) No single test runs the real ADK runner, the real `present_recommendations` and
    real Postgres together. `test_gemini_turn_golden.py` runs the real runner with a stand-in
    tool and a stand-in store (the hop from tool thread to reply write);
    `test_chat_api.py` runs the real endpoint, tool and store on Postgres with a scripted
    conversation in ADK's place. That the two halves compose is by inspection.
- **Latest verdict is by `suggested_at`.** Dismissing an older row while a newer `Suggested`
  row for the same work exists shows "Not for me" on that row but holds the book back only
  for the newer row's cooldown. New code creates such pairs only through the one-shot path.
- **One-shot pitches** (`log_suggestion`: CLI `--once`, both backends) have no `turn_id` and
  no list entry. A repeat now refreshes `suggested_at`, so the cooldown restarts.
- **`two_phase._resolve_active_pick` still writes `Read`**, although the design says new
  code stops writing it. Left as is (plan decision 5).
- **"Not for me" about a book with no pitch row** (reader-added, never pitched) only removes
  it from the list; nothing remembers the dislike.
- **Existing `Dismissed` rows start excluding at deploy** (new behavior applied to old data;
  the runbook counts them per user first).
- **A reader can type a fake `[APP NOTE` block.** It is not neutralised: every tool is
  scoped to that reader, so they can only mislead the Librarian about their own books.
- **Undo after Save removes the entry even if the book was already on the list** before the
  tap (a stale row in another tab): the save returns the existing entry and the row cannot
  tell. A 409 on Not for me always reads "On your list", also for a book being read;
  a reload shows "Reading now".
- **`PITCH_COOLDOWN_DAYS` is not in `deploy.yml`.** The deploy replaces the service's env, so
  the variable has to be added there to change the default durably.
- **The Claude backend** gets the same tools and prompt, but has no turn context: its
  pitches are recorded with no `turn_id`, so it has no rows and no note. Web chat always
  runs ADK.

### ADR-072: Why this rec — the Librarian's reasons are checked for existence only, follow the latest pitch, and the "because" wording is decided when the card is read (2026-12-10)

**Context:**
- GH #68, spec `docs/superpowers/specs/2026-12-10-to-read-list-design.md` Delivery item 3,
  plan `docs/superpowers/plans/2026-12-10-to-read-list-pr3.md`. Builds on ADR-070 and
  ADR-071. No migration: `suggestions.because_tropes` (JSONB) and `because_title` (Text)
  shipped in `e5f6a7b8c9d0`.
- No code computes which trope drove a match (candidate search returns work-level results),
  so the only source for "why" is the Librarian's own account.
- Many imported books carry no rating, so "a book the reader loved" cannot mean "rated 4+".

**Decision:**
- **Capture.** Each `present_recommendations` pick may carry `because_tropes` and
  `because_title`. `pitches.service.validate_because` keeps a trope only when it is a trope
  of that work (compared ignoring case and spacing, stored as the catalog spells it,
  de-duplicated, at most `MAX_BECAUSE_TROPES` = 3, NULL rather than `[]` when none survive)
  and keeps a title only when a work with that title is in THIS reader's history, their
  latest rating of it is not 1 or 2 stars, and it is not the pitched book itself (stored as
  the catalog title). Amended 2026-12-16: a book on THIS reader's To Read list (state `saved`
  or `reading`) also counts when it is not in their history; see "Saved books" below. Anything else, including a wrong type, drops that field. The pick is
  never refused over it, and `presented[*]` reports what was kept so the Librarian does not
  give the reader a dropped reason.
- **Existence only.** Both values are checked for existence, never for truth. What reaches
  the card is always a catalog trope name or a catalog title, never the model's free text.
- **Replace on re-pitch.** The reasons follow the latest pitch: a later pitch of the same
  book through `record_pitch` overwrites both columns, with SQL NULL when it has none (the
  column is `JSONB(none_as_null=True)`; without it SQLAlchemy stores the JSON value `null`,
  which reads back as None but is not `IS NULL`). One exception: a call in the SAME turn
  that sends no usable reason (the retry that shortens a refused justification; blank and
  malformed values count as none) is the same pitch and keeps them.
- **Wording by rating, computed at read time (owner decision 2026-12-10).** The entry
  payload gains `because_kind`: `"loved"` for 4 or 5 stars, `"read"` for unrated or 3
  stars, `null` for 1 or 2 stars or when the book is no longer in the reader's history.
  It is derived on every read from the reader's current history
  (`pitches.history_titles`, one query per list) and never stored, so the line follows
  later rating changes. `because_title` in the payload is null whenever `because_kind` is.
  "Latest rating" is the rating on the most recent read that has one, so an unrated re-read
  does not hide an earlier rating.
- **Saved books (owner decision 2026-12-16, GH #193).** A title on the reader's To Read list
  is a valid `because_title`, worded `because_kind: "saved"` ("Because you saved"). Counted:
  `to_read.state` in `saved` or `reading` (`TO_READ_ACTIVE_STATES`, the entries a reader calls
  "on my list"); not `finished` (it is in history then) or `removed`. History decides whenever
  the book is in it (a 1-2 star rating drops the reason even when it is also saved; a read and
  saved book is `loved`/`read`); the list is consulted only for titles history did not find, in
  one extra query. When two saved works share a title the most recently saved is named. Judged
  at read time like the rest: removed and never read, no line; read since, `loved`/`read`.
  Librarian prompt version 2 (ADR-096) allows the To Read list in `because_title`.
- **Highlighted first.** `GET /api/to-read` returns `because_tropes` filtered to names
  still linked to the work (in ranked order, spelled as the catalog does now) and puts them
  first in `tropes`, even when they rank below the top five; five chips in total, no
  duplicates. The card marks them `.chip--special` and shows the line. Both are gated on the
  data, not on `source === 'chat'`: a reader-added entry later saved from a chat row keeps
  `source: 'reader'` and does have a reason.
- **Tool schema.** `RecommendationPick.because_tropes` is `list[str]` defaulting to empty and
  `because_title` is `str` defaulting to `""`, not `X | None`, so the declaration Gemini is
  given holds a plain array and a plain string (no `anyOf` with a null type). The plan
  named the `| None` form; the stored value is NULL either way.

**Alternatives considered:**
- Computing the driving trope from the search vectors: no such code exists; out of scope.
- Storing "loved"/"read" on the pitch: rejected, the line would go stale when the reader
  rates or re-rates the book.
- Requiring a 4+ rating for `because_title`: rejected by the owner (unrated imports).
- Keeping older reasons when a re-pitch has none: rejected, they would sit beside a newer
  justification they do not belong to.

**Consequences / residuals (stated, not solved):**
- The reasons are the model's own account. A trope that is on the book but did not drive the
  match, or a read book the pick does not really echo, passes validation.
- Title matching is exact after lowercasing and collapsing spaces. "Martian" for "The
  Martian", or a title without the catalog's subtitle, is dropped; so is a trope written
  "Enemies/Lovers" when the catalog has "Enemies / Lovers".
- Two catalog works with the same title are judged together (the latest rating across both).
- **A freshly discovered book gets no highlight.** It has no tropes when it is pitched (deep
  enrichment runs in the background): the tools return an empty `tropes` list for it, any
  `because_tropes` sent are dropped, and nothing fills them in when the tropes land later.
  The prompt tells the Librarian to send none for it. Unchanged by the tool-tropes addition.
- The "because" line is clamped to two lines with an ellipsis at every width; the whole line
  is in the element's `title` attribute, which a touch screen does not show.
- The card's re-read badge shows the rating of the most recent read (which may be empty);
  the "because" line uses the latest rating that exists. They can differ by design.
- Nothing here was run against a live model: whether Gemini fills the fields, spells tropes
  as returned, and names history titles exactly is unmeasured.
- Only pitches made after this ships carry reasons; older cards show none.
- **The tools hand the Librarian each book's catalog trope names (owner-approved addition,
  2026-12-10).** Without this the Librarian had no tool that returned a book's tropes (only
  the Critic has `get_work_details`), so `because_tropes` could rarely match. Now
  `get_recommendation_candidates`, `search_internal_database`, `get_to_read_list` and
  `recall_pitches` return `tropes` on every item: `mcp.server.tool_trope_names`, the top 5
  in the To Read card's display order (`ranked_tropes`), as the catalog spells them, with
  genre/mood fallbacks and junk left out by `is_fallback_trope_name` and any name over 60
  characters skipped (never cut: a cut name would not match). The prompts tell the
  Librarian to copy from that list, spelled exactly. Tropes are loaded with one
  `selectinload` per call (pinned by a query-count test). Cost: about 135 characters per
  book at typical name lengths (334 at the cap), so about 1.4k characters for a set of
  ten, on each call by the Librarian and by the Critic. The Critic path is unchanged.
  Residual: `validate_because` still accepts a fallback trope if the model names one
  anyway; the tools no longer offer it one.
- The same-turn exception needs a turn context. The Claude backend has none (ADR-071), so
  there a retry that sends no reasons clears them. Web chat runs ADK.
- Reasons and justification can come from different calls: the justification is replaced
  only when a new one is stored (a refused over-long one keeps the old text), and the
  one-shot `log_suggestion` can add a justification to a row without touching its reasons.
- Python and SQL normalize titles slightly differently (non-breaking spaces, a few
  non-ASCII case mappings). A mismatch drops the line; it never shows a wrong one.
- Any trope linked to the work can be highlighted, including a genre or mood fallback row
  that the ranking otherwise pushes last. They cannot be told apart structurally (#69).
- A browser tab still on the previous bundle prints "Because you loved" for every non-null
  `because_title` until it reloads.
- ADK logs a conversion warning when the model sends `null` for either field (they are
  plain types); the pick is still presented with that field dropped.

### ADR-073: A work id the reader will see travels with its title; a requested save is its own pitch (2026-12-11)

**Context:**
- Bug 2026-12-11 (bugs.md): the Librarian recommended "Cinder" in prose while calling
  `present_recommendations` with the id of "Cress (The Lunar Chronicles, #3)", then saved
  Cress when asked to add "it". ADR-071 already listed "presenting is a prompt rule" as a
  residual; the same was true of WHICH book is presented or saved.
- The mesh is rebuilt each turn from text, so the model's only work ids for earlier books
  are the app note's. A book the reply discussed without presenting has no id there.
- A save of a book that was never presented had no pitch row, and a To Read card takes its
  reason only from a linked pitch (ADR-070, ADR-072).

**Decision:**
- **The title check.** `RecommendationPick.title`, `save_to_read(title)` and
  `update_suggestion_status(title)` are required. Before writing anything, the three tools
  compare it with the catalog title of the work id (`mcp.server.title_problem` ->
  `pitches/title_match.match_strength`) and refuse: `missing_title` (blank or not text) or
  `title_mismatch`. In `present_recommendations` the refusal is per pick, comes before
  `reader_asked` clears a dismissal and before the duplicate-id skip, takes no turn
  position, and does not block the other picks. In `save_to_read` nothing is written: no
  entry, no pitch, no cleared dismissal. In `update_suggestion_status` nothing is changed
  (a dismissal has no expiry, so it must land on the book the reader meant). The message
  names both titles (one line each, cut to 120 characters: both are untrusted text) and
  says to get the right id.
- **A match made only by cutting at a colon is checked against the catalog.** "Dune" for
  "Dune: House Atreides" has the same shape as "Babel" for "Babel: An Arcane History". When
  the match is of that kind (`BY_COLON`), the tool looks at up to 50 catalog titles that
  start the way the given title does (`_rival_work`); if the given title is another work's
  own title (`DIRECT`: equal, or equal without a trailing parenthetical), the pick is
  refused and the message carries that work's id.
- **The matching rule** (one pure function, parametrized tests). Both titles are folded:
  the repo's `_normalize` (lowercase, collapsed whitespace) after dropping accents,
  apostrophes and punctuation, reading `&` as `and`, and dropping one leading `the/a/an`.
  Accents are dropped on Latin letters only; in other scripts a mark is part of the word.
  A title's short forms are the title without a trailing parenthetical or bracket group,
  the title cut before one of its first four colons, and both. A title over 500 characters
  matches nothing (the comparison runs while the reader's presenting lock is held). Two titles match when one of them
  folded IN FULL equals the other in full or one of the other's short forms. One side
  always counts in full, so "Mistborn: The Final Empire" and "Mistborn: The Well of
  Ascension" do not match through their shared "Mistborn". Accepted: "Cress" for "Cress
  (The Lunar Chronicles, #3)"; "Babel" for "Babel: Or the Necessity of Violence"; "Legends
  and Lattes" for "Legends & Lattes". Refused: "Cinder" or "The Lunar Chronicles" for the
  Cress title; "Dune" for "Dune Messiah"; "Saga, Vol. 1" for "Saga, Vol. 2"; "Dune" for
  "Dune: House Atreides" when the catalog also holds "Dune".
- **The result says what was recorded.** Each presented item carries the catalog `title`
  and `authors`; the replies of `save_to_read` and `update_suggestion_status` name the
  catalog title (the latter used to name only the id). `update_reading_status` replies
  to `reading` with the catalog title too. It already resolves the work from title AND
  author (exact, normalized), never from an id, so it cannot attach to another volume; the
  lookup is now ordered so duplicates resolve the same way every time.
- **A requested save carries its reason.** `save_to_read` takes optional `justification`
  (the #128 contract: over 500 characters is not stored, the book is still saved, the reply
  says so) and `because_tropes` / `because_title` (through `validate_because`; what does
  not survive is dropped and the reply lists what the card holds).
  - The work has a pitch row for this reader (latest, any status): the entry links to it.
    Its justification is filled only if empty; its because-fields only if it has neither.
    `suggested_at`, `turn_id` and position are untouched, so its row stays under its reply.
  - It has none: `record_pitch` writes one (`Suggested`, context `chat`, the turn's
    conversation and turn ids, the turn's next position) and the entry links to it. No
    cooldown or dismissal gate: the reader asked. This also holds for a book already on the
    list with no pitch (added by hand, or saved before this change): the entry is kept as
    it is and gains the link (`toread.service.link_pitch`, which bumps `updated_at`).
  - A call that adds a reason to a book already on the list says so; "nothing to do" is
    only for a call that changed nothing.
  - A justification that is not text counts as none.
  - The save takes the reader's presenting lock (namespace 163) before reading the turn's
    next position, then writes entry before pitch: the lock order of ADR-071.
- **A save-created pitch puts the book's row under the reply**, in state "saved". That is
  intended: a book discussed and saved by request gets its row.
- **Prompts (both backends, parity-tested).** Present the book you name; to recommend a
  different volume, get that volume's id with `enrich_and_persist_work` first. Present
  whenever the reply is substantially about one book the reader could save that has no row
  in the conversation yet (with `reader_asked`); the old line that a book the reader
  brought up "needs no call" is gone. `reader_asked` keeps its meaning there: true only if
  the reader named or described the book. Save exactly what was asked; "it" is the book under
  discussion; never substitute another title's id; name every title saved; pass a
  justification with a save. The app note gains one line: its titles are catalog titles,
  match by title and not by position.

**Alternatives Considered:**
- Prompt rules only -> rejected: the rule "never recommend in prose without presenting"
  already existed and did not stop a swapped id; the model cannot see the mismatch.
- Have the tool resolve the work from the title instead of taking an id -> rejected: titles
  are not unique and resolving means enrichment, which belongs to
  `enrich_and_persist_work`. The check keeps the id as the identity and uses the title
  only to refuse.
- Fuzzy matching (edit distance, token overlap) -> rejected: "Cinder" and "Cress", or two
  volume numbers, are closer by any such measure than a title and its own subtitle form.
- Compare author as well -> not done: the model does not always have the author spelled as
  the catalog does, and a wrong refusal costs a turn. The authors are echoed instead.
- Refuse a save of a never-presented book, forcing a present first -> rejected: two calls
  for one request, and the reader asked for the save.

**Consequences / residuals:**
- **Never run against a live model.** `title` is required on both tools: a model that omits
  it gets `missing_title` (picks) or the backend's missing-argument error (`save_to_read`),
  and has to call again. The first chat turns after deploy are the smoke test: one
  recommendation turn (rows appear, titles match the prose) and one "add it to my list".
- **The check is about titles only.** Two works with the same title (two authors, or a
  duplicate catalog row) pass for each other. The echoed authors are the only signal.
- **A colon match whose other volume is not in the catalog passes.** "Dune" for the id of
  "Dune: House Atreides", or "The Hunger Games: Catching Fire" for the id of "The Hunger
  Games": the incident's own shape, when book 1's title is the series name. The catalog
  check sees only works that exist, only titles that start the same way (a different
  leading article hides a rival), and only the 50 shortest of those. A series name that is
  no book's title passes for any volume titled that way ("The Lord of the Rings" for "The
  Lord of the Rings: The Two Towers").
- **A trailing parenthetical on the given title is ignored** ("The Girl (Who Lived)" for
  "The Girl"), and symbols fold away ("C++" for "C").
- **A model can pass the check and still mislead.** The refusal names the catalog title, so
  the model can call again with it while its prose keeps the other name. The check forces
  the model to state which book the id is, and the result repeats it; it cannot make the
  reply agree. The row the reader sees always shows the catalog title.
- **Strict in the other direction.** Spelled-out numbers ("1984" / "Nineteen Eighty-Four"),
  translated titles, a re-worded series parenthetical ("Cress (Lunar Chronicles Book 3)")
  and subtitles set off by a dash are refused. `enrich_and_persist_work` returns only the
  id, so the first present of a freshly enriched book can be refused when the scouts'
  title differs from the one the model used. The refusal names the
  catalog title, so the cost is one more call. A catalog title with no letters or digits
  matches only itself.
- **Presenting a book the reply is about is still a prompt rule**, as is "save exactly what
  was asked": the tools cannot know what the reader asked for. `save_to_read` with a
  matching id and title saves any catalog book.
- **Enriching to present costs a fast-pass enrichment plus a queued deep pass** each time
  the Librarian swaps in a volume that is not in the catalog, and each time the reader asks
  about a book by name that is not in it (the "reply is substantially about one book"
  rule). That makes enrichment part of ordinary conversation about uncatalogued books; the
  per-user metering of #155 is the bound.
- **The Claude backend validates the whole call against the schema first.** A pick without
  `title` fails the entire `present_recommendations` call there with a validation error,
  not a per-pick `missing_title`; `because_tropes: null` is rejected the same way. Web chat
  runs ADK, where an untitled pick reaches the tool and is refused alone.
- **A save-created pitch starts its cooldown at save time.** Harmless while the book is on
  the list (the list already holds it back). If the reader removes it within the window,
  the remainder of the cooldown still applies, as for a presented book.
- **`recall_pitches` now also returns books that were saved by request** and never
  presented; their pitch row is the same kind of row.
- **An existing pitch keeps its justification even when the save sends a better one**, and
  its because-fields are filled only as a pair. A legacy latest row (`Read`, `Removed`)
  is linked as before and gets no new row under the reply.
- **Rows written on 2026-12-11 are not repaired** (bugs.md).
- **Amends ADR-071**: there `save_to_read` only linked an entry to an existing pitch and
  never wrote to `suggestions`; it now records the pitch when there is none.
- **The Claude backend** has the same schemas, descriptions and prompt, and no turn
  context: a save-created pitch there has no `turn_id` and no position.

### ADR-074: Four book formats, one normaliser, and a merge-aware cleanup of the stored ones (2026-12-11)

**Context:**
- GH #81: the catalog held `ebook` and `e-book`, `paperback`, `trade paperback` and `mass
  market paperback`, `audiobook` and `audio drama`. The Analysis page counted them as
  different formats, and 16 works had two editions for what a reader calls one format.
- Three places each kept their own list: the CSV import (`_BINDING_TO_FORMAT`), `PATCH
  /history` (`HISTORY_FORMATS`, ADR-061) and the To Read service (`VALID_FORMATS`). The paths
  fed by a model (`add_book_to_history`, `enrich_and_persist_work`) and `POST /books` stored
  whatever string they were given.
- `uq_editions_work_format (work_id, format)` is case-sensitive and allows one edition per
  spelling, so renaming `e-book` to `ebook` on a work that has both violates it.

**Decision:**
- **Four formats, owner's call:** `ebook`, `audiobook`, `paperback`, `hardcover`. Every
  variant collapses into one of them and no finer distinction is stored (mass market and
  trade paperback are both `paperback`; leatherbound is `hardcover`; audio CD and audio drama
  are `audiobook`).
- **One module, `core/formats.py`:** the vocabulary and the variant table.
  `canonical_format(value)` returns one of the four or None. `require_format(value)`
  returns one of the four or raises `UnknownFormatError` (a `ValueError`). Matching ignores
  case, surrounding whitespace, hyphens and underscores.
- **Nothing outside the four is stored** (owner's decision, 2026-12-11, during review of the
  PR; the first version of this ADR let unrecognised input through). Each boundary refuses in
  its own way and writes nothing:
  - `POST /books`, `PATCH /history`, the To Read routes: 422.
  - `add_book_to_history`, `enrich_and_persist_work`, `update_reading_status`: an `Error:`
    reply naming the four values, for the model to act on. A missing or blank format on the
    first two still means `ebook`.
  - `update_reading_status` no longer logs a read as `Unknown`. With no format from the
    reader, none on the To Read entry and no single edition with a usable one, it replies
    that nothing was logged and asks for the format.
  - The legacy Dagster ETL skips the row with a warning naming the format and title
    (`cleaning.drop_unknown_formats`, called from `HistoryIngestor.clean`). Skip rather than
    fail: one bad row should not stop a partition, and the log says what to fix.
  - The CSV import keeps its deliberate default: an unrecognised or blank binding is `ebook`
    (`imports/parsing._normalize_format`). The worker applies the same rule again to a row
    staged before this change.
- **A last line of defence under the boundaries.** `two_phase.enrich_fast` and
  `add_read_event` call `require_format` before opening a session, and
  `persist.merge_edition_and_narrators` calls it before creating an edition (a None format
  included), so a caller that skipped its own check raises instead of storing a fifth value.
- **An existing edition is still found by its exact string.** `merge_edition_and_narrators`
  looks that up first, so a pass that read a pre-cleanup spelling off an existing edition
  (the deep pass, the completion pass) updates that row instead of failing or adding a
  sibling. Only creation is restricted.
- **The model is told the four values**: both copies of the Librarian prompt, the tool
  docstrings, and an `enum` on `format` in the Claude backend's tool schemas.
- **Cleanup tool** (`etl/format_cleanup.py`, `scripts/cleanup_formats.py`, runbook
  `docs/runbooks/format-cleanup-81.md`): dry run writes a report of every operation by id;
  apply locks the tables, plans again and refuses unless the plan equals the report.
  - Survivor of a merge: the edition already spelled canonically, else the lowest id.
  - The survivor keeps its own `isbn_13`, `page_count`, `audio_minutes` and
    `publication_date` and takes a loser's only where its own is NULL; narrators are unioned.
  - Reading history is repointed. One reader with the same completion date on two merged
    editions is one read recorded twice: one row is kept, filled from the other where NULL,
    and the other is deleted. A differing rating, note or start date on the deleted row is
    listed in the report as `discarded`.
  - `to_read.format` and `import_rows.raw_format` are renamed too.
  - A stored format that cannot be mapped is listed in the report by table and id
    (`summary.unmappable_rows`), the dry run prints `BLOCKED`, and apply refuses while one
    exists, including one that appears after the review. A NULL format is not a fifth value
    and does not block.
  - The tool reads the foreign keys to `editions` and `reading_history` from the database
    and refuses if they are not the ones it handles.
- **No migration in the PR that added the normaliser and the cleanup tool (#198).** The
  CHECK constraint could not be added first: it would fail on the rows the cleanup exists
  to fix.
- **The database enforces it once the cleanup has run** (follow-up PR, 2026-12-11, after the
  production cleanup left only the four values). Migration `f6a7b8c9d0e1` adds
  `ck_editions_format_canonical` and `ck_to_read_format_canonical`:
  `format IS NULL OR format IN ('ebook', 'audiobook', 'paperback', 'hardcover')`. Both are
  declared on the ORM models too.
  - The migration locks both tables, counts non-conforming rows, and refuses with the values
    and counts per table if there are any, before adding anything.
  - Plain `ADD CONSTRAINT`, not `NOT VALID` then `VALIDATE`: inside one migration
    transaction the two-step form holds the same lock for the same time, and the scan is
    about 1,200 and a few hundred rows.
  - The migration writes the four values out and does not import `core/formats.py`. A unit
    test fails when `CANONICAL_FORMATS` stops matching them.

**Residuals:**
- **The constraint is exact-match and knows no variants.** Raw SQL, an operator script or
  new code that writes `e-book` or `Paperback` without going through the normaliser now gets
  an IntegrityError from the database, not a stored fifth value. Through the API that would
  be a 500, so the boundaries above still have to do the refusing. The works-merge tool
  moves existing editions between works and does not set formats.
- **Changing the vocabulary takes a migration.** Adding a fifth format to
  `CANONICAL_FORMATS` without replacing both constraints makes every write of the new value
  fail. The unit test that pins the migration's list to `CANONICAL_FORMATS` is the reminder;
  Alembic's autogenerate does not compare CHECK constraints, so the schema drift test
  (`test_migrations.py`) cannot be. A separate integration test compares CHECK constraint
  names between the models and the migrated database, for every table.
- **The exact-string lookup of an existing edition is now only reachable for the four
  values and NULL.** `merge_edition_and_narrators` still finds an existing `e-book` edition
  by that string; with the constraint in place no such row can exist. The code is left as it
  is, and its tests for that case drop the constraints first.
- **The cleanup tool stays in the repository** and still runs against the constrained
  schema (it plans nothing). Its integration tests drop the two constraints to seed the
  variants it was written for.
- **`import_rows.raw_format` gets no constraint.** It is a staging value; the worker maps it
  on the way out and the cleanup renames or reports what is stored.
- **NULL formats stay.** No new edition is created with one, existing ones are untouched,
  and `to_read.format` is NULL by design until the reader picks.
- **`/internal/complete-edition` takes a format** and is not validated: it only looks up an
  existing `(work_id, format)` edition and returns "missing" when there is none, so it
  cannot create one.
- **`enrich_and_persist_work` now has a third kind of return value**: a string starting
  `Error:`, besides a work id and None. The two programmatic callers (`agents/pipeline.py`,
  the Claude backend) never pass a format, so they cannot receive it.
- **The Librarian asks for a format more often.** "I read that" about a book with several
  editions and no To Read format now takes one more turn. How the model handles the new
  error replies has not been run against a live model.
- **The variant table is a list.** A spelling not on it is refused, not guessed. In stored
  data the cleanup reports it and will not apply until someone corrects the row or adds the
  spelling.
- **A discarded note is gone after apply** unless the operator acts on the report first. The
  tool does not concatenate notes.
- **Between deploy and the cleanup run** a work whose only ebook edition is spelled `e-book`
  gets a second, canonical edition the first time a read is logged against it. The cleanup
  merges it; this is the same thing that produced the 16 existing pairs.
- **The apply blocks everything but plain reads** on five tables for one transaction
  (EXCLUSIVE mode, so that a session that row-locks and then updates cannot deadlock with the
  tool's own row updates). A transaction already in progress makes it give up after 10
  seconds without changing anything. Taking five table locks can still deadlock with a
  request holding one and wanting another; Postgres aborts one of the two. Not exercised
  under load.
- **`availability_cache.payload`** holds Libby's own labels (`eBook`, `Audiobook`). They are
  display text from the library, not catalog formats, and are not touched.
- **Amends ADR-061**: `PATCH /history` now also accepts known variants and stores the
  canonical format; its own `HISTORY_FORMATS` set is gone.

### ADR-075: A catalog source's record is merged only when it is the book asked for, in an English edition of the format asked for; shared ISBNs are blanked, not adjudicated (2026-12-11)

**Context:**
- GH #145 (bugs.md 2026-12-11): prod holds 22 ISBNs on more than one work (19 on two works,
  2 on three, 1 on five; 49 works). The works-merge gate found it on 2026-07-15 and stopped
  trusting a shared ISBN without title agreement; the data stayed wrong.
- Every ISBN in `editions.isbn_13` comes from `ScoutManager.enrich`: the fast pass and the
  Flow-1 ETL through `persist_enriched_work`, the format-completion pass through
  `merge_edition_and_narrators`. No import column and no user input writes one.
- Both API scouts search by words and returned whatever ranked first. Hardcover searched by
  title, kept the hits by the same author and took the most read: a sequel lost to its
  series opener. When no hit matched the author it took the most-read hit of any author.
  Google Books asked for one result of an unquoted `intitle:<title> inauthor:<author>`
  query and took it. Neither result's title was compared with the title asked for, so the
  ISBN, and the rest of that record (pages, description, genres, contributors, dates),
  landed on the work.
- Seen in the live responses (2026-12-11, `test/data/scout_live`):
  - A Goodreads-style title in the query ("Cinder (The Lunar Chronicles, #1)", the shape
    of 293 of 1190 prod titles) makes Hardcover answer with the boxed sets first.
  - Searches return study guides, summaries, excerpts and sets next to the book ("...:
    Spark Notes", "Cinder: Chapters 1-5", "... Boxed Set: ...").
  - Hardcover's edition list is unordered and mostly translations for a popular book (582
    editions for Harry Potter, the first one Portuguese). The scout took the first edition
    whenever none had exactly the requested format string, and "ebook" never equals
    "Kindle Edition": that is where Polish, German and Hungarian ISBNs and page counts came
    from.
  - Hardcover's search-hit `subtitle` holds edition text ("Chapters 1-5" on Cinder, "The
    Illustrated Edition" on Harry Potter and the Philosopher's Stone).
  - Hardcover's first five hits for "The Shadow of the Gods" did not include the book.
- The source record's title was never stored. Nothing in the database says which member of
  a shared group, if any, is the ISBN's real book.

**Decision:**
- **The guard is `scouts/record_guard.judge_record`, called from `ScoutManager.enrich`**,
  the one place a scout record enters a row. The record's title is its title plus its
  subtitle where the source gives one apart (Google Books only; Hardcover's is not used).
  A refusal of every source means "book not found", so the rule accepts the ways one
  book's title is written:
  - **Labels are dropped first**: from both titles a kind of book (`: A Novel`, `: A
    LitRPG/Gamelit Adventure`: optional A/An, up to three words, then novel, novella,
    memoir, thriller, mystery, adventure, romance, story, stories) and an edition label
    (`Collector's Edition`, `- Ravenclaw Edition`); from the record's title also a series
    label (`: Book One of the Lunar Chronicles`). In a title asked for, "Dungeon Crawler
    Carl: Book 2" says which volume is meant, so it stays.
  - **Derivative**: a record whose title holds a word from a fixed list (spark notes, study
    guide, summary, analysis, sampler, excerpt, chapters N, workbook, companion, colouring
    book, trivia, boxed set, collection set, N books, omnibus, graphic novel, ...) or that
    Hardcover flags as a compilation is never the book, in either tier, unless the title
    asked for carries the same word.
  - **Direct**: the titles are equal under `pitches/title_match.match_strength` (ADR-073's
    folding: equal, or equal once a trailing series parenthetical is removed); or the title
    asked for equals one of the record's alternative titles in full (Hardcover: "Harry
    Potter and the Sorcerer's Stone" for "... the Philosopher's Stone"); or it is a series
    label that points at the record ("Dungeon Crawler Carl Book 4" for position 4 of the
    series "Dungeon Crawler Carl"). Accepted unless the record lists contributors and none
    is the author asked for (one name's words contain the other's, ignoring case, accents
    and punctuation).
  - **Subtitle** (weaker): one title equals the other's part before a colon or before
    `, or` ("The Hobbit" / "The Hobbit, or There and Back Again"); or both carry subtitles,
    the lead parts are equal and one subtitle holds the other as a run of words ("Babel: An
    Arcane History" / "Babel, or The Necessity of Violence: An Arcane History of the Oxford
    Translators' Revolution"). A series name before a colon has the first shape ("Dune" /
    "Dune: House Atreides"), so it is accepted only when all of these hold:
    - the source had **no direct match among its results**. Selection computes this
      (`direct_candidate`) and the record carries it; a record that does not say gets no
      weaker match. A direct title by a different author, or on a derivative, does not
      count as a candidate. *Amended 2026-12-29 (bugs.md):* not asked of a record whose
      title is the asked title followed by an alternative title beginning with "or"
      ("Cast Away: or, ...", "Twelfth Night, or What You Will", "Frankenstein; or, ..."),
      which is the same work; every other condition still applies. Residual: the author's
      OTHER book titled "X, or Y" passes beside a nameless "X" unless digits or a series named
      as asked say otherwise (number words and ": Book N" labels pass the digits check).
    - the record **lists contributors and one is the author**;
    - both titles hold the **same numbers** ("Saga: Volume 2" is not "Saga");
    - **record longer** ("Mistborn" asked, "Mistborn: The Well of Ascension" returned):
      refused if the record is past position 1 of a series named like the title asked for
      (Hardcover's `series_names` and `featured_series_position`, from the search hit);
    - **asked longer** ("Dune: House Atreides" asked, "Dune" returned): the source must give
      series data, and the record's title must not be the name of its own series. A source
      with no series data (Google Books) gets no match in this direction.
  - Anything else is another book. A record with no title is refused.
- **A catalog source's record that is refused is discarded whole** (owner's decision,
  PR #197 review). Nothing of it reaches the merge: no ISBN, page count, description,
  genres, moods, contributors, dates, rating or thumbnail, and the source is not listed in
  `source_priority`. One WARNING per discarded record names the source, the check that
  failed (`title:`, `derivative:`, `author:` or `subtitle match:` and why) and both titles
  and authors. Each source is judged on its own.
- **"Catalog source" is `BaseScout.catalog_record`**, True on `APIScout` (Hardcover, Google
  Books) and False on the LLM scouts. The style and trope scouts return no title to judge.
  The audiobook scouts' titles come from an Audible page or a model and often carry "Book
  1" or "Unabridged", which the title rule would refuse, so their narrators and minutes
  merge as before. No LLM scout returns an ISBN today; if one did, it would be merged only
  from an agreeing record.
- **When every catalog source is discarded, the scouts found nothing.** `enrich` returns
  `{}` exactly as when the sources return nothing, so the existing not-found paths apply:
  no work is created by the fast pass (POST /books 404, To Read add 422, import row
  `not_found`, the Librarian's enrich tool reports it could not resolve the book), and the
  completion pass ends `empty` without touching the edition.
- **Search and selection.** Both scouts search with `record_guard.search_title`: the title
  without trailing series parentheticals and labels. Hardcover asks for ten hits (was
  five). Results are ordered by `candidate_rank`: a real book before a derivative, the
  author's before another author's, a direct title match before a subtitle match, a match
  by the record's own title before one by an alternative title, a plain title before one
  with an edition label; Hardcover then by readers, Google Books by its own order. So
  asked "Dune" takes "Dune" and never "Dune: House Atreides" when both are returned.
- **Which edition.** A stored ISBN describes one edition, so it comes only from an English
  edition in the medium asked for (audio, ebook or print; `record_guard.medium` reads
  "Kindle Edition", "Audible Audio", "Mass Market Paperback" and falls back to Hardcover's
  `reading_format`).
  - Hardcover: the editions query is filtered to English, ordered by users and limited to
    40. Among those in the right medium that are not a boxed set: one with an ISBN first,
    then the exact format, then a US edition, then the most used. With none, the ISBN,
    edition date and audio minutes stay blank and the page count is the book's own.
    Amended 2026-12-24 (GH #304): the query also asks for the 20 most-used editions with
    NO language, as a list of its own. They are a FALLBACK: looked at only when no edition
    of the English list fits the medium asked for, so a book that had such an edition
    keeps the pick it had, for every caller (the fast pass, imports, the narrator repair,
    the completion pass). One of them is a candidate only when all of these hold: its
    title is the book's (a direct match with the title asked for or Hardcover's own, and
    no bracket naming another language: "Dune (German Edition)", "Dune (French)", "Dune
    (Deutsche Ausgabe)"; `record_guard.names_another_language`); its ISBN, if any, is in
    an English-language group; its country, if any, is an English-speaking one
    (`record_guard.ENGLISH_SPEAKING_COUNTRIES`); and, for a print edition, its format text
    says print (Hardcover files an edition nobody described as "Read": live, a Russian
    Pottermore ebook). Among them: one with an ISBN first, then the most used, then the
    exact format, then a US edition. The record says when the selected edition was one of
    these (`selected_is_unlabelled`) and the scout logs one warning for each such pick;
    the narrator repair never treats one as a verified fill, never fills a length from
    one, and no narrator is borrowed from an unlabelled audio edition this rule refuses.
    Residuals, all only when the book has no English-labelled edition in the medium: a
    translation with no language, no country, and no ISBN or one in an English group is
    taken when its title is the book's exactly, or the book's with a bracket that holds
    the translation's own series name or subtitle ("Cinder (Luna-Chroniken, Band 1)"), or
    a language or word the lists lack; and an unlabelled large-print or library-binding
    edition is taken as a labelled one would be. And the book's own
    page count is used only for a NEW work's first edition: the completion pass
    (`edition_only`) takes a page count only from an edition in the MEDIUM of the format
    it fills (print, ebook or audio: a paperback fill can store a hardcover's count), from
    Hardcover and from Google Books alike.
  - Google Books: a volume is one edition. Its ISBN is kept only when the volume is English
    and `saleInfo.isEbook` matches the medium asked for; never for an audiobook.
  - Last check, for every source and medium (`record_guard.english_isbn`, applied in both
    scouts and again at the merge): an ISBN is stored only if it is 13 digits in an
    English-language registration group (978-0, 978-1, 979-8). A source's language label
    can be wrong: Hardcover files 9783748087328 (978-3) under a Dungeon Crawler Carl
    edition it labels English, US and Audible, and the audiobook request stored it.
- **The repair blanks every member of a shared group**
  (`etl/isbn_repair.py`, `scripts/repair_shared_isbns.py`, runbook `isbn-repair-145.md`).
  Selection: `isbn_13` also present on an edition of a different work. Dry run writes a JSON
  report (every edition id, its work title, its ISBN); `--apply --report` recomputes the
  selection under `LOCK TABLE editions IN SHARE ROW EXCLUSIVE MODE` and writes only if it is
  exactly the reported set (edition id, work id and ISBN). Statements name their columns.
- **A live smoke script, never CI**: `scripts/scout_smoke.py` runs a title list through the
  fast scouts against the real APIs and prints what each source returned, the guard's
  verdict and what would be stored. The unit tests replay recorded responses; only the
  smoke shows what the sources answer today.
- **No migration.** A unique constraint on `isbn_13` is not added: one work's ebook and
  audiobook editions may hold the same ISBN, and a cross-work uniqueness rule would turn a
  wrong ISBN into a failed enrichment.

**Alternatives Considered:**
- Drop only the ISBN and keep the rest of a disagreeing record -> built first, then
  replaced: an integration test showed the wrong book's page count overwriting a correct
  one on an existing edition, and its description and genres feed recommendations.
- Refuse every match that needs a colon cut -> built second, then replaced: with
  whole-record discard it made common titles impossible to add.
- Rules written from the API documentation -> replaced after the first live run: the
  documented `subtitle` field turned a correct record into "Cinder: Chapters 1-5", and no
  document mentions study guides or the edition order. The rule is now derived from
  recorded responses and re-checked with the smoke script.
- Take Hardcover's `default_ebook_edition` / `default_physical_edition` -> rejected: live,
  Cinder's default ebook has no ISBN while another English ebook edition has one, and
  Beware of Chicken 2's default physical edition is a 1500-page "Web Novel".
- Fall back to an English edition of another format for the ISBN -> rejected (owner): the
  ISBN would describe an edition the reader does not have. Only the book-level page count
  is used then.
- A second guard in `persist_enriched_work` / `merge_edition_and_narrators` -> not done:
  persist sees one merged row and not which record a field came from.
- Judge the audiobook scouts' records too -> not done here; it is the same class of risk
  (the Audible lookup takes the first search hit) and is listed below.
- Keep one owner per shared group -> not done: no stored fact identifies it. The provable
  rule is to look each shared ISBN up at its source and keep the member that passes this
  same guard; that is a re-fetch.
- Title-only guard (no author) -> rejected: two works with one title exist in this catalog,
  and live "Cinder" returns five books of that title by five authors.

**Consequences / residuals:**
- **Live result, 2026-12-11** (`scripts/scout_smoke.py`, 35 titles: the titles of #145 and
  its review plus ten popular books; run once each for ebook, audiobook and paperback on
  the final code): 35 found in every format; with an ISBN 29 (ebook), 26 (audiobook), 35
  (paperback); no ISBN outside the English-language groups, no study guide. Before this change, on the same list:
  31 found, 4 not found, 1 study guide accepted, 10 ISBNs with a non-English registration
  group (Polish, German, Hungarian, ...) and one stored value that is not an ISBN.
  The stored ISBNs were not checked one by one against a third source: they are the ones
  Hardcover files under an English edition of that medium.
- **Fewer ISBNs, by design.** Six of the 35 ebooks and nine of the audiobooks have none:
  the sources hold no English edition of that medium with an English-group ISBN. Before,
  such a row took a print or foreign ISBN. The registration group says where a publisher
  registered, not the language, so an English book from a publisher registered in
  Germany, the Netherlands or India also ends blank.
- **A title the sources spell differently can still be "not found"**: a translated or
  abbreviated title, a subtitle set off by a dash, spelled-out numbers, an author under
  another name, a subtitle match from a record that lists no author. If both sources are
  discarded the book cannot be added by that title and an import row ends `not_found`,
  where before it was created with whatever the sources returned. The WARNING line
  `... record discarded` is the measure after deploy.
- **The lists are lists.** A guide titled without any derivative word, a kind of book or
  an edition label that is not listed, is not recognised. A novel whose own title holds a
  derivative word ("The Companion") is found only when asked for by that title.
- **Trusted as given**: Hardcover's series names, positions and alternative titles. An
  alternative title is an edition's title, so a record also answers to the title of a set
  that contains it.
- **A later volume can still pass as its series opener** in one case: the title asked for
  is also a series name ("Mistborn"), the source has no series data (Google Books, or a
  Hardcover hit with none), its results hold no direct match, and the only candidate is
  "Series: Volume Title" by the same author. Covered by a test that states it.
- **A subtitle match by the same author that is not a series volume passes**: asked
  "Relentless", only candidate "Relentless: The Long Road Home" by that author.
- **Hardcover's ten hits may still not include the book**, and its `reading_format` is
  sometimes wrong (an "Audiobook" edition filed as "Read"); the format text wins.
- **Existing works are not re-judged.** Wrong descriptions, page counts, genres and
  single-work wrong ISBNs written before this change stay; only shared ISBNs are repaired.
- **The audiobook scouts are not judged** (above).
- **Same title and same author name** (a reissue under one title, two authors with one
  name) passes the guard.
- **Blanked editions stay blank** until a completion pass runs for them: the history
  format-change endpoint enqueues one when the target edition has no ISBN
  (`api/main.py`). A bulk re-fetch is not built.
- The repair's lock makes writers of `editions` wait for the length of the apply
  transaction (two reads and one UPDATE), and the apply gives up after 10 seconds behind a
  writer.

**Amendment (GH #230, 2026-12-25).**
- *A record titled "<its series>: <the title asked for>" is a subtitle match.* Newly accepted:
  a record whose part after its first colon is the title asked for, when the source lists the
  part before the colon as one of the record's series ("Orris and Timble: The Beginning" for
  "The Beginning" by Kate DiCamillo; "Mistborn: The Final Empire" for "The Final Empire"),
  under every condition of the subtitle tier (the record lists the author, no direct match
  among the source's results, the same numbers). Only Hardcover gives series data, so Google
  Books' and Open Library's records of that shape are refused as before, as another book's
  (the ISBN cross-check still refutes "Saga 2: Origins" asked as "Origins"). Nothing accepted
  before is refused now.
- *Another source can contradict Hardcover's record* (`record_guard.contradiction`,
  `ScoutManager.corroborate`, run at the end of `collect`): another catalog record the guard
  accepts and that lists the author, which shares no ISBN with Hardcover's, has genres none
  of which is comics, a graphic novel or manga (whole genres, as slugs: "comic-fantasy",
  "Comic Novel" and "comical" are not) while Hardcover's has one, and Hardcover's record lists
  someone the other does not. **In practice the genre test decides:** two sources rarely share
  an ISBN (each picks its own edition), and Hardcover usually lists more people (illustrators,
  narrators' co-credits) than Google Books. Then Hardcover is asked for the book that holds
  the other record's ISBN (each request sent once, with the light timeout). A record found
  that way holds the other source's edition, so it is corroborated by that ISBN and is used
  when the guard accepts it and it lists the author, whichever edition it then picks for the
  format; it is not compared again. If the lookup finds the same book, it is kept. Otherwise
  Hardcover's record is kept when it names the asked title by its own title (a real graphic
  novel the reader asked for; the review's constructed example, not observed data, is "Twins"
  by Varian Johnson with a Google Books record that says "Juvenile Fiction" and lists the
  writer only), and left out when it matched only by an
  alternative title or a subtitle (the adaptation's shape). The edition fill does not make
  the extra request (`bounce=False`): it keeps or leaves out by the same title rule.
  Residuals: Hardcover alone, or with sources that give no genres (Open Library), is not
  checked; an adaptation not tagged as comics, or one whose other source lists the adapter
  too, passes; the series backfill and the work rebuild ask each source on their own and do
  not run this step. Found by the second review's probes, not by live data: a real graphic
  novel Hardcover holds under "<title>: <subtitle>", asked by its short title, is left out
  when Hardcover lacks the other source's ISBN (a thinner record, not a wrong one); an
  adaptation titled exactly like the novel is kept when the ISBN lookup finds nothing (it
  needs the novel absent from both search pages); a Google Books category written as a path
  ("Juvenile Fiction / Comics & Graphic Novels / General") is not read as comics, so it can
  contradict a correct record, which the own-title rule then usually keeps. The
  empty-duplicate rule has its own cost: a real book with no readers and no ISBNs (an
  ASIN-only release) loses to the same author's "<title>: <subtitle>" record with readers,
  and a search entry without an `isbns` key counts as having none; no captured fixture
  carries that key, so the live shape is not pinned by a test.

**Amendment (GH #399, 2026-12-30): an accepted record's names are not all its Authors.**
- *Context.* A record this ADR accepts gave the work every contributor it listed. Google
  Books' `authors` and Open Library's `author_name` carry no roles, and the scouts call each
  name an Author: translators ("Elena Grau" on "Endurance", eval of 29 Dec; "David Wyllie",
  recorded), publishers ("Aethon", "ACTUS", "Perfection Learning Corporation", recorded), a
  narrator ("Nicol* Williamson", recorded) and the author in a second spelling were stored as
  co-authors. Owner's decision, 30 Dec (#347, 347-C).
- *Decision* (as mended after the PR's independent review). In `ScoutManager.merge`
  (`_merge_contributors`, `_why_not_vouched`, `_role_says`), every name from a source not in
  `SOURCES_WITH_ROLES` (only Hardcover, by `source_name`; Google Books, Open Library and any
  source not known to name roles are judged, the safe default; the model scouts list no
  contributors) is stored as an Author only when:
  - Hardcover lists the person under a role that vouches; this is decided FIRST, and a
    Hardcover role that vetoes keeps the name out whatever follows (`_role_says`, whole words
    of the role, case ignored, in this order: a foreword, introduction or afterword vetoes,
    "Author of the Foreword"; then "author", "coauthor" or a word ending in "writer" vouches,
    "Translator and Author", "Co-Author", "Ghostwriter"; then translator, editor, narrator or
    cover artist vetoes, "Editor-in-Chief"; anything else, "Illustrator", "Contributor",
    "Creditor", words in other languages, neither vouches nor vetoes; no role vouches); or
  - it is the ONE person, among all the sources list, whom the record guard's own author
    check (`record_guard.author_listed`) matches to the Author asked for, or to one part of a
    joined asked credit as the author-credit repair splits it (`credit_shape`: "A and B", "A &
    B", "A, B"), and it is not a shorter name than that part (`_the_asked_author_means`):
    "Brandon Sanderson" for "Sanderson", both names of "Terry Pratchett and Neil Gaiman". Two
    people matching ("Will Smith" and "Zadie Smith" for "Smith") vouch for neither, and a
    source listing the asked spelling is one such person, so another's variant makes two; or
  - another source without roles lists them too.
  One source listing a name several times is one source. "The same person" is the merge's
  existing comparison (`person_key` or `persist.same_author_spelling`). A name not kept is not
  stored under any role; one warning line counts them, each with its source and why ("no
  second source confirms" or "Hardcover lists them as <role>"). With no Author asked for
  (None, empty or spaces: an import row with a blank author) nothing is judged, as before the
  rule. Hardcover's own credits are stored as before; one with no `contribution` is an Author
  (its scout's reading since the start). The Author asked for is the merge's first credit and
  is never dropped: with a single source answering, it stays and the source's other names go
  unless they match it. Only new merges change; stored works are not touched (#230).
- *Rejected.* Keeping single-source names under an "unknown" role: persist and every reader
  show role "Author" only, so the row would carry a name nobody can place; and the rule
  belongs where the sources meet, not in each scout, which cannot see the others. A veto by
  every non-Author Hardcover role (the first version): it would drop a real author Hardcover
  files as "Writer", "Co-Author" or "Contributor".
- *Residuals.* A real co-author whom only one source without roles lists is lost (accepted).
  Hardcover listing the asked author by an initial ("D. Lunde" for "Darrin Lunde") is not the
  asked spelling (the guard refuses that record), so another source's fuller spelling is kept
  as a second Author. Role words in other languages ("Autor", "Traductor", "Herausgeber") are
  neutral, as is a role of punctuation only, which counts as no role and vouches. A combined
  role reads by the order above: "Coauthor's Editor" vouches. With a short asked credit that
  two listed people match ("Tolkien" with "J.R.R." and "Christopher Tolkien" from one source),
  both are dropped, the right one with them. The only listed name holding the asked words is
  taken for the asked author even when it is a placeholder ("Various Authors" for "Various").
  A role written without Latin letters (a translator's role in Russian or Japanese) counts as
  no role and so vouches. A lone roleless source that lists only another person sharing the
  asked surname (asked "Tolkien", the source lists only "Christopher Tolkien") is still
  vouched for, as on main: he is then the one person the asked credit can mean.
  A Hardcover Illustrator, Contributor or Adapter is no veto: both roleless sources listing
  that person still make them an Author. Spelling pairs the comparison does not join count
  as two people when two sources list the other spelling: "Darrin P. Lunde" / "Darrin
  Lunde", "Earl W. Emerson" / "Earl Emerson", "ALEXANDER SOLZHENITSYN" / "Aleksandr
  Solzhenitsyn" (a middle initial is a separate, smaller issue); and a lone source's fuller
  spelling of the asked author is kept when no source lists the asked spelling ("Darrin P.
  Lunde" asked as "Darrin Lunde": the guard's check cannot tell it from "Brandon Sanderson"
  for "Sanderson"). A publisher, translator or narrator both roleless sources list, with no
  Hardcover veto, is still an Author. Over every recorded answer the change dropped only
  wrong names (PR #400).

### ADR-076: Style tags are rows of a vocabulary; the database refuses free text and misfiled tags; one service writes them (2026-12-12)

**Context:**
- GH #72, #82, #178. Style values were free text written by a model: 1,168 distinct
  "styles" on prod, 59 of them a clean tag, one paragraph about one book linked to 141
  others, one row serving five fields. The approved design
  (`docs/superpowers/specs/2026-12-11-style-vocabulary-design.md`, PR #200) replaces them
  with tags from a vocabulary: closed scales for the eight radar axes, seeded lists that
  grow through proposals, web evidence first and gated memory for the gaps.
- PR #200 shipped the vocabulary seed, validator, scout and merge rules with no database.
  This ADR is the data model and its single writer, the first of four PRs
  (`docs/superpowers/plans/2026-12-12-style-vocabulary-build.md`). Nothing in the
  application reads or writes the new tables yet.
- ADR-068 (get-or-create under concurrency), ADR-070 (one service owns a table's writes)
  and ADR-074 (a CHECK written out in the migration, pinned to the code by a test) are the
  patterns followed.

**Decision:**
- **Eight new tables, migration `a7b8c9d0e1f2`, beside the legacy style tables**, which are
  not touched: `style_fields`, `style_vocabulary`, `work_style_tags`,
  `author_scouted_style_tags`, `author_style_tags`, `narrator_style_tags`,
  `edition_style_tags`, `style_scout_records`. Scopes are `book` (works and authors share
  one vocabulary), `narrator` and `edition`.
- **The database enforces the structure.**
  - A tag name is one to three words of letters, each with at most one hyphen, at most 48
    characters. A sentence cannot be stored.
  - `match_key` must equal the name lower-cased with hyphens as spaces, and
    (entity, field, match_key) is unique: two spellings of one tag cannot coexist.
  - A vocabulary row's (entity, field, kind) must exist in `style_fields`: no invented
    field, no field in the wrong scope, no field that is a scale for one tag and a list for
    another.
  - A scale tag has a position, unique in its field; a list tag has none; a scale tag is
    never `proposed`.
  - An alias sits only on a `rejected` row, points at a row of the same entity and field,
    and never at itself.
  - A link row repeats its tag's (entity, field, kind) under a composite foreign key, and
    each link table pins `entity` with a CHECK. A narrator tag cannot be linked to a work
    whichever way it is tried. No link table has a text column for a value.
  - `provenance` is NOT NULL, `evidence` or `memory`.
  - One scale tag per owner per field (partial unique index).
  - A narrator's `consistency` and an edition's `production_quality` cannot be `memory`.
  - A scout record belongs to exactly one work, author, narrator or edition; each has at
    most one.
- **`style_vocab/service.py` is the only writer** and makes no model, network or embedding
  call. `store_scout` replaces an entity's links and scout record as a whole, in the
  caller's transaction, under a transaction-scoped advisory lock on the entity
  (`pg_advisory_xact_lock(72, hashtext('<entity>|<id>'))`). It resolves names through the
  vocabulary: approved links; a rejected tag with an alias links the alias target; a new
  evidence tag in a list field becomes a `proposed` row (`INSERT ... ON CONFLICT DO
  NOTHING`, then re-read) and is linked; anything else is dropped and reported.
- **Readers see `approved` tags only**, of either provenance. A proposed tag is linked from
  the moment it is proposed, so accepting it needs no re-scout.
- **No "disputed" state (owner decision, 2026-12-12).** A book can be told in more than one
  grammatical person. When evidence and memory name different persons both are stored,
  each with its provenance, and both are read. `perspective` holds up to five tags, sized
  for two persons, one viewpoint count and two modifiers; only the total is enforced, not
  that mix. This replaces the spec's disputed-person rule.
- **The blended author profile is stored, not computed at read time.**
  `author_scouted_style_tags` is the scouted prior; `author_style_tags` is the blend of it
  (worth two works) with the author's works' tags. The reader PR scores tag overlap in SQL
  across the catalog, which needs rows to join. The service recomputes an author's profile,
  under that author's lock, whenever it stores the author's prior or one of their works.
  Changing the weight is `recompute_all_author_profiles`, with no re-scout.
- **The research note is kept** on the scout record, for the latest scout only. It is the
  audit trail for a tag, and it lets a vocabulary change be re-classified without paying
  for the grounded search again. It is replaced by a re-scout, so it does not accumulate.
- **A failed re-scout does not wipe tags.** Too little evidence for an entity an earlier
  scout tagged leaves the tags and the record's coverage, and notes the attempt.
- **Thin is capped at the entity's field count** (an edition has two fields).
- **The seed is written out in the migration**, with deterministic ids. A unit test fails
  when `vocabulary.py` and the migration differ. The test suite's per-test reset re-inserts
  the seed with the migration's own function.
- **This supersedes #178.** There is no (category, name) pair to constrain in the new model;
  the legacy `styles` table gets no constraint and is retired in the third PR.

**Alternatives considered:**
- **No field on the link, field read from the vocabulary row** (the spec's sketch). Simpler,
  but then "one scale tag per owner per field" cannot be a database rule. Rejected for the
  composite key: the repeated columns cannot drift because the foreign key holds them.
- **A CHECK listing every (entity, field) pair** instead of `style_fields`. Rejected: a
  table can be joined and extended by an INSERT.
- **A generated `match_key` column.** Not used: a plain column with a CHECK gives the same
  guarantee and keeps the schema drift test's comparison simple. Whether Alembic compares
  generated columns cleanly on Postgres was not tested.
- **Computing the author profile at read time.** Always fresh and no invalidation, but it
  cannot be joined in SQL. Kept as `compute_author_profile` and used to test the stored one.
- **ON DELETE CASCADE from works, authors, narrators and editions.** Rejected: a merge tool
  would silently discard paid-for tags. A foreign-key error is the better failure.
- **Four scout-record tables**, one per entity. Rejected for one table with four nullable
  foreign keys and a CHECK that exactly one is set: one query lists every thin entity.

**Residuals:**
- **The service, not the database, enforces**: the per-field maximum for list fields, Title
  Case and qualifier words in a new tag, that an edition with tags is an audiobook, that an
  alias target is approved, that a link's tag is not `rejected`, and replace-as-a-whole. Raw
  SQL can break any of these.
- **The name CHECK knows shape, not meaning.** "darker than baseline" is three words of
  letters and passes it; the service's validator refuses it. A character name passes both
  and is then an invisible `proposed` row until the discriminator (fourth PR) refuses it.
- **A stored author profile can be stale.** It is not recomputed when a vocabulary row
  changes status or when a work's authors change; whoever does those must call the service.
  Reads filter on `approved`, so a removed tag never shows; a tag that should have been
  promoted can be missing until the recompute.
- **A re-scout that succeeds with less evidence replaces a richer one.** Only a failed one
  is prevented from wiping tags.
- **The new foreign keys block deleting a work, author, narrator or edition that has tags.**
  The works-merge and contributor-dedup tools do not handle the new tables. Harmless while
  the tables are empty; the enrichment PR must teach them first. `format_cleanup` tolerates
  the two new references to `editions` and refuses a merge that would delete an edition
  with tags, rather than move them.
- **The advisory lock covers only writers that go through `store_scout` and
  `recompute_author_profile`.** Within one `store_scout` call every lock (the entity, then
  a work's authors by id) is taken before the first vocabulary insert, so two single calls
  cannot deadlock on them. That holds per call, not per transaction: a caller that makes
  several `store_scout` calls in one transaction can deadlock with another doing the same,
  and Postgres then aborts one (nothing half-written). The rule for callers is one
  `store_scout` per transaction. The ordering was reasoned and its lock set is tested
  directly; the deadlock it prevents was found by review, not reproduced.
- **The test suite's vocabulary reseed is this migration's.** A later migration that changes
  `style_fields` or `style_vocabulary` must update `test/conftest.py`, or database tests
  run against a vocabulary that is not head's.
- **Vocabulary embeddings are NULL** until the reader PR's operator step.
- **The decisions log table** (`style_vocabulary_decisions` in the spec) is not built here;
  the audit columns on the row are. The log comes with the discriminator.
- **Downgrading drops the tables**, and with them any tags stored by then.
- **Executed locally** against a throwaway `pgvector/pgvector:pg16`: the migration tests,
  the constraint tests and the service tests, including three two-connection races. Not
  exercised: the migration against production data (it reads none).

### ADR-077: Readers use a work's style tags when it is tagged and its legacy styles when it is not; one candidate pool on the distance scale (2026-12-12)

**Context:**
- GH #72, #82, #178; second of the four PRs in
  `docs/superpowers/plans/2026-12-12-style-vocabulary-build.md`. ADR-076 built the tables.
  Nothing is tagged on prod until the re-scout, and afterwards the catalog is mixed for as
  long as the re-scout takes, so every reader has to handle both kinds of work at once.

**Decision:**
- **One rule, one place.** A work is tagged when it has a scout record with outcome
  `tagged`. A tagged work is read from the tag tables only; any other work from the legacy
  tables as before. `style_vocab/reads.py` holds the rule; no reader re-implements it.
- **Matching weights**: evidence 1.0, memory 0.6, the author's blended profile 0.3 and only
  in a field where the book has no tag of its own. The profile says what the author
  usually writes, so it may fill a silence but never outweigh or contradict the book.
- **Search**: a requested style is an exact tag (by match key) or is mapped to the nearest
  approved book tag by embedding. A tagged work scores the mean over the requested styles
  of `1 - similarity x weight`. That is a distance, so tagged works share one pool with the
  trope arm and the legacy style arm, and the existing exclusion rule applies unchanged.
- **Exclusions**: a tagged work is checked against its own tags, at full weight whatever
  the provenance, and never against its author's profile.
- **Tag embeddings** are cached in `style_vocabulary.embedding` ("field: Tag — definition"),
  written only by `service.store_tag_embeddings`, which never overwrites. The operator
  command fills them; the search tools fill missing ones on first use once a work is tagged.
- **Radar**: scale step / (steps - 1) for a tagged work, the old projection for the rest,
  one vote per read work. **Cloud**: every tag of the five cloud fields, as spelled.
- **Agents**: `get_work_details` returns lists per field for a tagged work, with no author
  overlay; the Analyst prompt carries the approved book tags.

**Alternatives considered:**
- Merging tagged and untagged works by rank (the plan's first wording). Rejected: it needs
  an intrinsic score anyway once no untagged work is left, and while few works are tagged
  it lifts their weakest matches above strong untagged ones.
- A similarity floor for mapping free text to a tag. Not added: no data to set it from, and
  a weak mapping already yields a large distance.

**Consequences / residuals:**
- Tagged and untagged works are scored by different measures on one scale; on a request
  for several styles a partly matching tagged work can rank below an untagged work whose
  single paragraph is near the averaged request. Not measured on real data.
- A tagged work whose tags are all still `proposed` reads as having no style.
- A new book with not enough evidence will have neither tags nor (after PR C) legacy rows.
- The Analyst's tag list is the seed; the database's list can differ after PR D.
- Search scores tagged works in Python over the matched tags' link rows: linear in the
  catalog per requested style.
- Equal scores now order by work id (previously arrival order).
- **Executed locally**: the unit suite; against a throwaway `pgvector/pgvector:pg16`, the
  mixed-catalog reader tests and a comparison of every reader's output with a recording
  made from the previous commit. No real embedding call was made.

### ADR-078: The evidence scout writes tags for new books in its own task behind a mode switch; the catalog is re-scouted by a budgeted, resumable plan → report → apply tool (2026-12-12)

**Context:**
- GH #72, #82, #178; third of the four PRs in
  `docs/superpowers/plans/2026-12-12-style-vocabulary-build.md`. ADR-076 built the tables,
  ADR-077 the readers. Nothing wrote tags. The scout is up to eight model calls per
  entity, one of them grounded and billed; a book with an audiobook is four or more
  entities. The deep-enrichment task already has a retry economy (`empty_deep_pass` 503s,
  give-up at 8 redeliveries) that a paid side effect must not join.

**Decision:**
- **A mode, default unchanged.** `STYLE_SCOUT_MODE` = `legacy` (default; no tag is written),
  `both` (legacy style scout as before plus the evidence scout) or `tags` (evidence scout
  only). An unknown value is `legacy`. deploy.yml sets it from a repo Variable, defaulting
  to `legacy`, because `--set-env-vars` would wipe an out-of-band setting. The model
  settings are not in deploy.yml (an unset Variable would render an empty value).
- **Its own Cloud Tasks request.** After a deep pass that returns `done` or `redirected`, or
  an audiobook edition completion, the work's style scout is enqueued as
  `POST /internal/style-scout/{work_id}`. It scouts the work, its audiobook editions, its
  authors and its narrators that have no scout record (so an author is scouted once). It
  answers 200 for every outcome it can see; a failed subject is noted on its scout record
  (`service.record_scout_failure`); a provider outage stops the request; no model call
  starts after a 150 s budget; at most 3 rounds and 2 redeliveries. An `empty` deep pass
  requests nothing, because it is redelivered up to 8 times.
- **One pipeline** (`style_vocab/pipeline.py`) sequences research → evidence gate →
  classify ×3 → memory probe and gate → memory fill → combine, with no database. Callers
  read names in one short session, scout with none open, and store in one short
  transaction per entity (one `store_scout` per transaction).
- **Two models**: `STYLE_RESEARCH_MODEL` (grounded) and `STYLE_CLASSIFY_MODEL` (ungrounded),
  both defaulting to the grounding model. Research stays on `gemini-2.5-flash`: grounding is
  billed per grounded prompt there with 1,500 free a day, against per search query and
  5,000 free a month on Gemini 3+ (pricing checked 2026-12-12; runbook).
- **The re-scout tool** (`etl/style_rescout.py`) plans by structural facts only: no record
  (`never_scouted`); a search that did not fire or a scout that raised, past 7 days
  (`failed_due`); thin past 30 days (a work published within a year) or 180
  (`thin_due`); or an ids file. A tagged, not-thin entity is never due; a re-scout that
  again finds too little evidence waits the thin interval. The report lists every entity
  with a hash; apply refuses an edited report, needs `--max-calls` and
  `--max-grounded-calls`, reserves each entity's worst case before starting it, stops
  cleanly at the budget or on a provider outage (one pause for a transient one), skips
  what was scouted since the report, and is resumed by running it again. One apply at a
  time (a session advisory lock in its own namespace, 173). `--sweep` plans only what is
  due and applies at once: the manual thin-book sweep; no schedule is created.
- **An entity that vanished between plan and apply is skipped and reported**, not refused:
  a run spans hours of live traffic and merges, a vanished entity costs nothing and cannot
  be written wrongly, and refusing would force a new review of an unchanged remainder.
- **Rollback is a tool, not a hand-written DELETE** (`etl/style_rollback.py`): plan the
  entities whose record was written in a window, review, apply exactly that list through
  `service.delete_style_tags`, recompute the affected authors' blends; refuse on drift or
  while a re-scout runs.
- **Maintenance tools**: on a merge the survivor keeps its own tags and record; with none it
  takes the loser's; otherwise the loser's are deleted. Blends are derived: deleted with an
  author and recomputed for the authors of a merged cluster and for a surviving author.
  Each operation is in the plan by id and is a token of the reviewed report (a move that
  became a drop refuses the apply). The format cleanup keeps refusing (it cannot plan an
  edition merge once the tag tables exist); the ISBN repair deletes nothing.
- **Metering**: enrichment's calls write usage rows for the reader who added the book, like
  every scout. The operator tool has no user; it tallies tokens in memory and prints them.

**Alternatives considered:**
- Running the scout inside the deep-pass request: rejected. Four or more entities of up to
  eight calls each would outrun the request, and a timeout would redeliver the whole paid
  deep pass.
- Refusing an apply when an entity has vanished: rejected (above).
- Teaching the format cleanup to move edition tags: dead code (it plans nothing once the
  tag tables exist).

**Consequences / residuals:**
- Two tasks for two new books by the same new author can both find the author unscouted and
  both pay for it; the second store replaces the first. The same holds for enrichment and
  the re-scout touching one entity at the same moment.
- A call already in flight when the 150 s budget passes can run for the client timeout
  (120 s) and longer inside the SDK's own 429/5xx retries, past Cloud Run's request
  timeout; the queue then redelivers, and the subject in flight is paid for again (at most
  twice more).
- A re-scout killed mid-entity loses that entity's calls; it has no record and is taken
  again by the next run.
- The per-user and global grounded budgets count usage rows by model name, so with the
  classify model equal to the grounding model every style-scout call counts as grounded.
- The works-merge recompute list is decided at plan time; a work in the cluster tagged
  between plan and apply can leave a blend stale until that author's next store.
- Cost figures are assumptions until the pilot's printed token totals replace them.
- Style-scout tasks share the enrich queue's 4 concurrent dispatches with deep passes; one
  holds a slot for up to about 4 minutes, so a bulk import drains more slowly in `both` or
  `tags` mode.
- A non-outage error while storing a re-scouted entity (a deadlock, say) is noted on its
  record, so the entity waits the 7-day failed interval although its paid calls were made.
- Contributor dedup has no reviewed-report gate (as before): its apply re-plans the style
  operations it printed in the dry run rather than comparing against them.
- **Executed**: locally the whole unit suite, and against a throwaway
  `pgvector/pgvector:pg16` the re-scout, rollback, tag-merge, pre-migration works-merge and
  deep-pass integration suites; the whole suite in CI. No model, search or embedding call
  was made: the scout is a fake everywhere.

**Addendum 2026-12-12 — scout models (owner):** research and classification both stay on
`gemini-2.5-flash` through the catalog re-scout, which becomes the baseline; the planned
Flash-Lite classification comparison is dropped (the direction is an upgrade). A move to
Gemini 3/4 is evaluated afterwards under GH #193. Details: `docs/runbooks/style-rescout.md`
§3.

### ADR-079: The style scout's prompts are versioned files; every scout record names the versions that produced it (2026-12-12)

**Context:**
- GH #14 asks for external, versioned prompt files for every agent. The owner pulled the
  style vocabulary scout forward (milestone 4 keeps the rest): a ~2,000-entity catalog
  re-scout (ADR-078) is about to run, and once it has, a prompt change can only be judged,
  and the affected entities re-scouted, if each stored result says which prompt text
  produced it. Until now the twelve style prompts were Python strings and nothing recorded
  which text a record came from.

**Decision:**
- **One file per prompt the model sees**, `src/agentic_librarian/style_vocab/prompt_files/*.md`:
  four research questions, the two research retry instructions, the evidence classify
  prompt, four memory probes and the memory classify prompt. Front matter carries
  `version: N` and, for classify and memory classify, the few words that name each kind of
  subject (`subject.work: one book`). The body is the template, used byte for byte.
  Placeholders are `{lower_case}`; rendering refuses a missing or unused value and
  substitutes once, so a title or a research note containing `{title}` is never expanded.
  Values that are computed (joined names, the series line, the vocabulary's field listing,
  the memory subject line) stay in Python. Loaded with `importlib.resources`
  (`style_vocab/prompt_store.py`), because production runs the installed wheel.
- **Whole prompts, not shared fragments.** The research footer and the probe rules repeat
  across files so each file reads as the full prompt and its version means exactly one
  text. The identity lines a research prompt and its probe both ask for (the memory gate
  compares them) are checked equal by a unit test instead of shared.
- **The move changed no byte.** `test/data/style_prompt_golden.json` holds what the old
  builders rendered for 28 cases (every builder; series line or none; zero, one or several
  names; braces in titles and notes), captured at the base commit; each case renders it
  exactly while its prompts are at the captured version and is skipped, by name, once one
  moves on.
- **A text cannot change without a version bump.** `prompt_files/manifest.json` pins a
  sha256 for every (file, version) ever shipped. A unit test fails when a file no longer
  matches the pin for its version, when its version went down, or when a new version is not
  pinned. `python -m agentic_librarian.style_vocab.prompt_store --update-manifest` only ever
  adds pins and refuses to re-pin a version. The whitespace pre-commit hooks skip the folder.
- **`style_scout_records.prompt_versions`** (JSONB, nullable; migration `b8c9d0e1f2a3`):
  `{file: version}` for the prompts that entity's scout actually sent: its research prompt,
  any retry instruction (the scout reports them on the note), and classify, probe and
  memory classify only when those calls were made. The pipeline records a phase when it
  starts, so a failed call counts as sent. Written only by `service.store_scout`, which
  refuses a malformed map. A failed re-scout that keeps earlier tags keeps their versions;
  `record_scout_failure` writes none (the scout raised before producing a result).
- **No backfill.** Existing rows stay NULL: "scouted before versioning". Prod's pilot rows
  used research prompts older than version 1, so 1 would be false.
- **The re-scout tool** records the checkout's versions in its report and dry-run output,
  and its coverage counts each kind's records by research prompt version.

**Alternatives considered:**
- Shared fragment files (footer, probe rules) with their own versions: rejected. Each
  record would carry fragment keys, and a reader would have to know how fragments compose
  to tell which prompt text a record saw.
- Content hashes on records instead of versions: rejected. Unreadable in a query, and an
  integer orders the history.
- YAML front matter: rejected for a dependency the project does not have directly; the
  front matter is flat `key: value`.
- Backfilling version 1: rejected (above).

**Consequences / residuals:**
- The vocabulary listing inside the classify prompts comes from `style_vocab/vocabulary.py`
  and is not versioned here; a vocabulary change is its own migration.
- Python-side wording (the series line, the memory subject line, "unknown" for no names) is
  guarded by the golden cases only while the prompt versions are unchanged. A change there
  should bump the prompt that renders it.
- The model names are not on the record (they are in the re-scout report and settings).
- Records written between PR #209 merging and this migration, and by `record_scout_failure`,
  have NULL versions.
- Rule 11: `StyleScoutRecord` has the column, so loading the entity before the migration
  fails. The writers need the migration; the merge, delete, dedup and rollback paths are
  column-explicit and are tested at `a7b8c9d0e1f2` (`test_style_prompt_versions_db.py`).
- Migrate before merge (ADR-058): additive and nullable, so the code still in production
  runs unchanged on the migrated table.
- **Executed**: locally the whole unit suite (3987 passed), and against a local
  `pgvector` Postgres the new prompt-versions suite (migration round trip on a scratch
  database; works merge, plain delete and rollback at `a7b8c9d0e1f2`) and every style and
  migration integration test; the whole suite in CI. The wheel was built and inspected for
  the prompt files; the image workflow loads them from the production image. No model call
  was made.

### ADR-080: JSON style research deferred to #193 (prompts and parser preserved, inactive); retired prompt versions kept; missed-search diagnostics (2026-12-12)

**Context:**
- The research step's note (ADR-078) is labelled lines (`VERIFIED:`, `SOURCES:`, identity
  lines) plus `- Point: finding` bullets, parsed by regexes. A JSON answer would make each
  finding's status explicit. Prod stores 50 line-format notes, kept so a tag can be audited
  and a vocabulary change re-classified without paying for the search, so whatever reads
  notes must keep reading them.
- Gemini's JSON mode (`response_json_schema`) cannot be combined with the search tool on 2.5
  models (Gemini 3+ only), and research runs on gemini-2.5-flash, so a JSON answer can only
  be requested in the prompt.
- In the 50-record pilot, 5 of 12 editions needed a second research call because the first
  came back with no search record. Only the retry's answer is stored, so whether those misses
  were real (no search) or a missing record (searched, no metadata) is unknown.

> **Correction (2026-12-14, ADR-089):** these trials asked for `gemini-2.5-flash`, but Google
> retired that model on 2026-12-01 and was already answering this project's requests with
> `gemini-3.5-flash-lite` (a probe with the prod key returns `modelVersion:
> gemini-3.5-flash-lite`). So "a JSON answer comes back with no grounding record" was observed
> on 3.5 Flash-Lite, not 2.5 Flash, with the JSON format requested in the prompt only. Gemini
> 3+ documents an enforced JSON schema (`response_json_schema`) together with the Google
> Search tool. The two-call split (line-format research, then a separate step) stays until
> that combination is re-tested on the pinned model: GH #193 part B.

**Live trials (gemini-2.5-flash with grounding; no database):**
- Trial 1 (15 grounded calls, the cap): a JSON version of the research prompts on five
  subjects. All 5 final answers parsed as JSON (each in a ```json fence; the 9 retry answers
  were not kept). For four subjects the grounding record held no queries and no sources on
  all 14 calls, retries included, so the gate refused them as "search did not fire" (trial 1
  could not tell an absent record from an empty one). **The sources
  those answers cited were real**: each cited 5 to 10 distinct
  `vertexaisearch.cloud.google.com/grounding-api-redirect` links, and the sampled ones resolve
  to real review pages (novelnotions.net and Medium reviews of Piranesi, the Chicago Review of
  Books on James, boldly.blue on Le Guin). The line-format control searched and had its record.
- Trial 2 (8 of 10 grounded calls; one call per subject, no retries; the full
  `candidates[0].grounding_metadata` dumped for every call):

  | Subject | Prompt | web_search_queries | grounding_chunks | grounding_supports | search_entry_point | Redirect links in text | Parsed JSON | style_findings |
  |---|---|---|---|---|---|---|---|---|
  | Harrow the Ninth | JSON, no URLs | 0 | 0 | 0 | no | 0 | yes | 13 |
  | Piranesi | JSON, no URLs | 0 | 0 | 0 | no | 0 | yes | 8 |
  | James | JSON, no URLs | 0 | 0 | 0 | no | 0 | yes | 9 |
  | Ursula K. Le Guin | JSON, no URLs | 0 | 0 | 0 | no | 0 | yes | 7 |
  | Piranesi | JSON, with URLs | 0 | 0 | 0 | no | 16 | yes | 9 |
  | James | JSON, with URLs | 0 | 0 | 0 | no | 11 | no (unquoted URLs) | None |
  | Piranesi | lines | 2 | 11 | 9 | yes | 0 | - | 10 |
  | James | lines | 2 | 10 | 12 | yes | 0 | - | 12 |

  For all six JSON calls `grounding_metadata` was **None**, not empty; `finish_reason` was STOP
  throughout. Asking for URLs does not cause it (the no-URL variant lost the record too); the
  JSON answer format does. JSON parse failures across both trials: 1 of 11, and that one came
  from requesting URLs.

**Decision:**
- **The scout keeps the line-format research prompts** (`research_*`, version 1). JSON
  research is deferred to the model upgrade review, GH #193: on Gemini 3+ an enforced schema
  can be combined with the search tool, and #193 tests whether the record survives (see
  issues.md).
- **The JSON prompts are preserved, inactive**: `research_work_json`, `research_author_json`,
  `research_narrator_json`, `research_edition_json` (`research.RESEARCH_JSON_PROMPTS`, version
  1), rendered by the same builders with `as_json=True`. They ask for no URLs (that caused the
  one parse failure) and for the same style points as the line prompts (a test keeps them in
  step). They are pinned in the manifest and covered by golden cases. A test checks that an
  answer in exactly the shape they ask for parses into every `ResearchAnswer` field. Separate
  names, not versions of `research_*`: a version is what the scout sent, and these are never
  sent.
- **The JSON-first parser stays.** `parse_research_note` reads a JSON research answer when an
  object can be read (fences and prose tolerated, `core/llm_json.json_payload`, shared with
  `LLMScout._safe_extract_json`), has a `verified` or `style_points` key and fits
  `ResearchAnswer`. Otherwise it uses the line parser, unchanged. Values go through the line
  parser's own readers, so the same facts give identical `IdentityFacts` and memory-gate
  verdicts in either format. The gate never trusts model-reported sources; `style_findings`
  counts found points that say something and is None when there is nothing to count.
- **The classifier reads `note.evidence_text`**: a line note as stored, a JSON answer rendered
  in the line format. The classify prompt keeps its version and its input keeps the shape it
  was written and trialled for. The memory gate's title search reads the same text.
- **Retired prompt versions are kept** in `prompt_files/history/<name>.v<N>.md`, byte copies,
  checked against the manifest. `prompt_store.load(name, version)` and
  `prompt_store.pinned({...})` render them. The golden test renders every case at its
  captured version, which supersedes ADR-079's "skipped once it moves on". None exist yet:
  the JSON work never shipped a `research_*` version 2, so those pins were dropped, not
  retired.
- **Missed-search diagnostics.** `GroundedAnswer.grounding_record` says whether the provider's
  record was absent (no `grounding_metadata`), empty (metadata, no search queries) or present.
  Each research call whose search did not fire records a `MissedSearch` on the note
  (`missed_attempts`): attempt number, absent or empty record, answer format (fenced JSON,
  bare JSON, unreadable JSON, lines, prose, empty), redirect-link and other-URL counts, and
  answer length. It never records the answer text. The scout logs one line per miss
  (`style research missed search {json}` at WARNING: subject, entity and those fields), so
  deep enrichment shows them in Cloud Logging. The re-scout apply prints them on each entity's
  progress line and tallies them by kind in its summary. **No column**: the experiment needs
  the run's console and the logs only.

**Consequences / residuals:**
- A miss with an absent record and redirect links in the answer searched; one with an empty
  record did not, as far as the provider says. Absent with no links stays ambiguous.
- Python-side wording shared by every version of a prompt (series line, "unknown" for no
  names) now fails the golden cases of older versions too; a change there must be
  version-aware.
- A malformed JSON answer can still yield a verdict from the line regex (it matches
  `"verified": true`), as the same answer would have before; it is classified from its raw
  text.
- `pinned` uses a ContextVar, which thread pools do not inherit; it is for tests and trials.
- The missed-search log line is plain text with a JSON object in it (the app has no
  structured-logging setup); Cloud Logging indexes it as text.

> **Note (2026-12-15, ADR-093):** #193 re-tested JSON + search on 3.5 Flash-Lite. The record
> was not lost because of the JSON format: Gemini 3+ leaves every search it does not cite out of
> `groundingMetadata`, and under a schema it cites none. The grounded scouts now ask for an
> enforced schema with search over the Interactions API, whose search steps record every
> search. Collapsing this research/decide split into one schema call is the next step; the
> discriminators keep the two calls until then.

### ADR-081: The style re-scout runs as Cloud Run jobs, with its reports in a Cloud Storage bucket of its own and the apply pinned to the approved report's SHA-256 (2026-12-13)

**Context:**
- The re-scout tool (ADR-078) ran on the owner's PC through the Cloud SQL proxy. On
  2026-12-13 a run against prod was killed by low system memory and its console output was
  lost. The catalog batches take hours a day for about two days, then a weekly sweep.
- The workflow is plan → owner reviews the report → apply exactly that report (CLAUDE.md
  rules 6 and 7). A Cloud Run job's disk is gone after each run, and a scheduled job has fixed
  arguments, so "the reviewed report" needs a home and a way to be named.
- Progress already lives in the database, not the report: an entity whose scout record shows
  an attempt at or after the report's `generated_at` is skipped, so re-running the same
  report continues. Apply never wrote to the report.

**Decision:**
- **Reports in Cloud Storage.** Every `--report` (and `--ids`) accepts `gs://bucket/object`
  as well as a local path, through one small module, `etl/report_store.py` (the only Cloud
  Storage seam; tests fake it). Same semantics both ways: a plan never overwrites (local
  exclusive create; Cloud Storage `if_generation_match=0`, so of two writers to one name one
  wins); apply reads the exact bytes. A create whose first attempt landed before a client
  retry hit the precondition is recognised by reading the object back (same bytes = ours).
  `google-cloud-storage` is now a direct dependency (it was already locked through
  google-cloud-aiplatform; the lock diff adds no package).
- **The approval pin.** The dry run prints the report's SHA-256. `--expect-report-sha256` (or
  `STYLE_RESCOUT_EXPECT_REPORT_SHA256`) makes an apply refuse any other bytes, and
  `--require-report-sha256` refuses when no pin is set. The apply job reads a fixed object
  (`.../style-rescout/approved/catalog.json`) with `--require-report-sha256` in its fixed
  arguments and the pin in its environment, created as `unapproved` (not a SHA-256: refused).
  Approving = copy the report to the fixed path + `--update-env-vars` the pin. The pin also
  covers what the entity hash does not (labels, `generated_at`, a whole new self-consistent
  report copied over the path).
- **One database, two addresses.** The proxy labels the database `localhost:5433/...`, Cloud
  Run's socket `/cloudsql/<instance>/...` (`database_label` now names the socket instead of
  `None:None`). Apply still refuses a different address unless `--accept-report-database`
  (or `STYLE_RESCOUT_ACCEPT_REPORT_DATABASE`) names the report's address exactly: needed only
  for a report planned through the proxy. A plan made by the job itself (a one-off execution
  with `--dry-run` args) matches.
- **`{stamp}` in a plan's `--report`** becomes the plan's UTC time, so the sweep job's fixed
  arguments write a new report each run. Apply refuses it.
- **Jobs** (`infra/11-style-rescout-jobs.sh`): `style-rescout-apply` (1,200 grounded / 9,600
  calls a run, 20 h task timeout) and `style-thin-sweep` (§7's command, 4 h), the app image,
  `python -u -m agentic_librarian.etl.style_rescout` (the image has no `scripts/`), one task,
  `--max-retries 0`, 1 vCPU, 1 GiB. A dedicated job SA (Cloud SQL client; secretAccessor on
  `librarian-db-url` and `librarian-google-search-key` only; objectAdmin on the reports bucket
  only). A dedicated bucket: the backups bucket holds database dumps. Scheduler triggers
  (daily 00:30 and Mondays 01:30 America/Los_Angeles) are created paused, with a scheduler SA
  holding `roles/run.jobsExecutor` on the two jobs only. deploy.yml moves both jobs to each
  verified image as its last step, skipping jobs that do not exist yet; the deployer gets
  `iam.serviceAccountUser` on the job SA (its `roles/run.admin` already covers job updates).

**Why the 20 h timeout:** about 1,200 entities a day at concurrency 2 and an assumed (not
measured) 60 s per entity is 10 h, plus up to ~35 min re-checking done entities at one per
second; 20 h is ~2x margin and still ends by 20:30 Pacific, so a run never spends into the
next quota day.

**Alternatives considered:**
- Reuse the backups bucket: rejected, the job SA would reach database dumps.
- Pin the object generation instead of a SHA-256: storage-specific, and a local report
  uploaded from the PC would have no generation to review against. The SHA-256 is the same
  for the local file, the uploaded object and the copy.
- Drop the database-address check for pinned reports: rejected; the check stays strict and
  the cross-address case is named explicitly.

**Consequences / residuals:**
- Two runs at once are refused by the apply's advisory lock (a scheduled run while a hand run
  is going exits 1 with nothing spent). The sweep and the daily batch should not both be
  enabled: on a Monday the later one would refuse while the other runs, and together they
  could reach 1,500 grounded calls, the whole free allowance.
- A timeout or a killed task loses only the in-flight entities' calls; the next run of the
  same report continues. The apply lock is released when the server sees the killed task's
  connection close; if that connection is left half-open, a run started right after a
  cancel can refuse ("another apply is running") until the server drops it. Nothing is
  spent either way. A local write killed mid-way can leave a truncated report, which
  apply refuses; a Cloud Storage upload is atomic.
- `jobs update --set-env-vars` would wipe the pin; the fixed `--require-report-sha256` turns
  that into a refusal, not an unreviewed apply.
- The per-entity duration behind the timeout is an assumption; the first job run's log
  timestamps replace it.
- deploy.yml lists the jobs before updating them; a setup-script run during a deploy can
  leave a job on the previous image until the next deploy.

### ADR-082: Author credits from the wrong record are repaired by plan → report → apply; combined credits split only onto existing rows, near-duplicates merged only on a shared work, wrong contributors named by the operator (2026-12-13)

**Context:**
- GH #203. Before #197 (ADR-075) a scout could hand back another book's record, and its
  contributors were linked to the work asked for (three comics creators on *Tomorrow, and
  Tomorrow, and Tomorrow*; Harper L. Woods on *What Lies Beyond*). Before #142 an import cell
  holding several names became one author row ("James Patterson, David Ellis"). A count on
  2026-12-13 found 54 combined-credit author rows among authors due for style scouting; each
  was being scouted as one author. Nothing cleaned the existing rows.
- **No stored evidence says where a contributor came from.** `work_contributors` is (work_id,
  author_id, role): no source, timestamp or order. The source record was never kept
  (ADR-075). So "credited on no record that passes the guard" cannot be computed from the
  database.
- The house pattern for destructive catalog repairs: structural distinguishers only (the #69
  lesson), a reviewed report, an apply that consumes exactly it and refuses on drift with
  operation-tagged tokens (ADR-060, ADR-075, ADR-078, ADR-081).

**Decision:**
- **One tool, three classes** (`etl/author_credit_repair.py`, `scripts/repair_author_credits.py`,
  name rules in `etl/author_credit_names.py`, runbook `docs/runbooks/author-credit-repair-203.md`).
- **Combined credit** = the name splits on ", ", " & " or " and " (whitespace-bounded) after
  gluing suffixes back ("King, Jr."), it holds no organization word ("Society", "Press",
  "Audio", ...), it is not a one-comma "Last, First" name, AND every part names an existing
  author row (case-insensitive, the `uq_authors_name_lower` key). A duplicated credit
  ("Casualfarmer, CasualFarmer") whose one name has no row gets that row created. Parts with
  no row are created only with `--create-missing-authors`, only when another part matched and
  they are full names. Each link of the combined row becomes one link per real author (same
  role) where missing; the combined row is retired.
- **Near-duplicate** = two rows linked to the SAME work whose names fold to one person:
  punctuation, initials (one name's initials a subsequence of the other's, at least two full
  words), word order, or one spelling edit (two for words of nine letters or more; both
  words at least five letters, same first letter). Never across a suffix, different
  initials, an initial against a full name, or short given names. Survivor: more links, then
  a name with no comma, then the fuller name. Left for the operator: a spelling difference
  with equal links, and a group in which any two names are not near-duplicates of each other
  ("Edward W." and "Edward Q." both beside a bare "Edward Robertson"; Codex review, PR #217).
  *Amended 2026-12-23 (GH #285):* a fifth basis, `spacing`: two rows on the SAME work whose
  names are one name under the catalog lookup's author fold (`two_phase._author_key`: case,
  spacing, punctuation and decomposable accents removed). The word-by-word rules above never
  matched initials written together ("C.G. Drews" / "CG Drews": "C.G." is two words once
  the periods go) or a surname written as one word or two ("LeGuin" / "Le Guin"), the shapes
  of the four author-row pairs counted in prod. The shared-work condition is unchanged: such a
  pair on two different books is still not merged (residual, below). With equal link counts a
  `spacing` pair is left for the operator like a `spelling` pair (`--survivor`): the survivor
  rank prefers more words and the longer name, which would keep "Cormac Mc Carthy" over
  "Cormac McCarthy" (PR #303 review). The basis, like the others, is asked of any two rows
  credited on one work whatever their roles.
- **Survivor names (owner review of the prod dry run, 2026-12-13).** The row with more links
  survives, but never with an ALL-CAPS or oddly spaced name when a well-formed variant is in
  the group: it takes that variant's name (`rename_author`, run after the deletes, which free
  the name's `uq_authors_name_lower` key). Accents are not judged ("Hernan Diaz" is right).
  `--survivor <author_id>` (repeatable, hashed with the inputs) picks the row and name in a
  detected group and resolves a tied spelling pair; it never creates a merge (no group, two
  choices in one group, or a conflicting group: refused).
- **Deleted style data is archived in the report (owner rule: style data is test material).**
  `style_archive` copies every style row the apply deletes, in full: legacy links (style
  name, category, attribute type, author name), scouted tags (field, name, status,
  provenance, scouted_at), scout records (every column, including the research note and
  search queries; also a survivor's own record that a move replaces) and blends. Read in the
  dry run's snapshot; not part of the hash.
- **The style rows of every retired author and every merge survivor are fingerprinted in the
  plan**: counts, record outcome and a digest of the scout record's time and attempts and of
  which tags it holds. A re-scout of the same size between dry run and apply is drift, and so
  is a scout stored on a survivor that a move would overwrite (Codex review, PR #217).
- **Wrong contributors are the operator's decision.** The dry run lists, report-only, every
  contributor whose only work is this one on a work with other contributors and who is not
  corroborated by a combined credit on that work; the operator writes the wrong links to a
  `--remove-links` file and plans again. An author left with no work is retired.
  `--exclude-authors` leaves named rows alone.
- **Every dependent row is handled by name** (the FKs have no ON DELETE action):
  `work_contributors` repointed, added or deleted as planned; legacy `author_styles` moved to
  a merge survivor (dropped where it holds that style already) and deleted with a combined or
  orphaned row; `author_scouted_style_tags` and `style_scout_records` follow the house merge
  rule on a merge (survivor keeps its own; with none it takes the loser's) and are deleted
  with a combined or orphaned row; `author_style_tags` (derived) deleted with the author and
  recomputed for every surviving author whose works changed. **A combined credit's style data
  is never moved to a real author**: it was scouted for two people at once.
- **Not touched**: work style tags and legacy work styles (about the book, not the credit),
  narrators, embeddings (none per author), `availability_cache` (string-keyed, expires),
  `import_rows.raw_author` (the reader's input), chat text.
- **The gate.** The report (local or `gs://`, through `report_store`, never overwritten) lists
  every operation as a tagged token and the operator's inputs, hashed together. Apply: optional
  `--expect-report-sha256` pin; refuses another database unless `--accept-report-database`
  names it; in one transaction takes the tool's advisory lock (namespace 203), refuses while
  the style re-scout apply holds its lock (173), `LOCK TABLE authors, work_contributors,
  author_styles IN SHARE ROW EXCLUSIVE MODE` (10 s lock timeout), takes every listed author's
  style lock, re-plans from the recorded inputs and refuses unless the operations equal the
  reviewed ones in both directions.
- **Amended 2026-12-23 (GH #285): which row a NEW credit goes to.** Until now persist
  (`etl/persist.find_person`) reused an author row only for the same name ignoring case, so a
  new book by "CG Drews" made a second row beside "C.G. Drews" (prod held four such pairs),
  each then style-scouted as its own author. Persist now credits a new book to the ONE
  existing row whose name is the same spelling in another spacing or punctuation
  (`persist.same_author_spelling`). With no such row, or with several, it creates a row as
  before: it never chooses between two rows, which stays this repair's reviewed decision.
  The rule (narrowed in the review of PR #306; it first used the catalog lookup's fold, which
  also equated "Jo Walton" with "J. O. Walton", "Ali Smith" with "A. Li Smith", accent-only
  spellings, and names in scripts where the fold drops a vowel sign or voicing mark): the
  letters, in order, are equal once case, spacing and punctuation are set aside, with no
  accent or mark removed; and where one name writes as one word what the other writes as
  several, one of them a single letter, the one word must be all capitals in a name that
  also holds a lower-case letter ("CG Drews" / "C.G. Drews", "TL Greylock" / "T. L. Greylock";
  not "Jo Walton" / "J. O. Walton"). A name written all in capitals shows no initials, so
  "JO WALTON" is not "J. O. Walton" and "HOMER" is not "H. Omer" (second review of PR #306:
  the capitals were first read off the word alone). Words of several letters may be joined
  ("LeGuin" / "Le Guin"). The four pairs prod held all match. It applies to every contributor
  of every row persist writes, whatever the role and the path (chat, import, deep pass, ETL),
  and the row it picks is the one whose works feed that author's blended style profile.
  Why this does not contradict the decision above: that decision is about MERGING existing
  rows, which moves every work of the merged row and is destructive, and the alternative it
  rejects is fuzzy matching, where the names are different spellings ("Jon Smith" / "John
  Smith"). This rule equates only the same letters in the same order, and attaching one new
  credit moves nothing. It is the author counterpart of what ADR-091 did for narrators at
  persist (words in order), wider in ignoring where the spaces fall between capitals and
  between whole words, narrower in removing no accent.

**Alternatives considered:**
- Split on any separator: rejected; "Royston and District Local History Society", "Ware,
  Ruth" and "Martin Luther King, Jr." are one name each. Requiring every part to exist is the
  structural test.
- Catalog-wide fuzzy author matching: rejected; "Jon Smith" and "John Smith" on different
  books are usually two people. On one work they are almost always one.
- Re-fetching each work's records to judge contributors with the #197 guard: not built here.
  It needs API keys and network calls in an audit, and the sources' answers change. #201's
  cross-check source is the place for it.
- Allowing a vanished operation at apply (as the re-scout does): rejected for a destructive
  repair; any difference refuses.
- Moving a combined credit's tags to its first real author: rejected (owner's instruction,
  2026-12-13; the profile describes two people).

**Consequences / residuals:**
- Merging moves all of the loser's works. A loser row that also carries an unrelated
  person's book of the same name moves it too; the report lists every work of every merged
  row for that check, and `--exclude-authors` is the escape.
- A split can create a near-duplicate pair on one work that the same run cannot see (it
  detects before splitting); the runbook's verify step re-runs the audit until clean.
- *(2026-12-23, GH #285)* Two author rows that differ only by spacing or punctuation and are
  never credited on one work stay two rows: the tool has no catalog-wide class for authors
  (the narrator repair has one for `punctuation`, ADR-091). A works merge that folds two
  copies of a book credited to the two spellings puts both rows on the survivor, and the next
  audit then finds them.
- Most `contributor_review` entries are real one-off co-authors; the list is a reading aid,
  not evidence.
- The lists are lists: an organization word not listed, or a suffix not listed, is not
  recognised; a combined credit whose parts are spelled differently from their rows is
  report-only.
- While the apply holds its table locks, enrichment that writes authors or contributors waits
  (seconds; style recomputes run inside). A deadlock with a live style store makes Postgres
  abort one transaction; for this tool that is a refusal with nothing changed.
- A live work style scout (`STYLE_SCOUT_MODE` `both`/`tags`) that read the work's authors
  before the apply committed, then waited on an author's lock, recomputes the blend of an
  author the apply just deleted; that insert fails its foreign key and the task records a
  failed scout (paid calls lost, retried later). Found by adversarial review, not
  reproduced; the window is the apply's transaction (seconds).
- The style archive is a copy taken at dry-run time. A legacy link, scouted tag or scout
  record that changes before the apply makes the apply refuse (tokens and fingerprints).
  Blends are not fingerprinted: a blend recomputed between the two runs (a work of a retired
  author scouted) is deleted as it then is, and the archive holds the dry run's version.
- *(2026-12-23 amendment)* Two different people whose names are the same letters ("LJ
  Andrews" and another "L. J. Andrews") share one author row from the second one's first
  book on, with no review; `--exclude-authors` does not help there (nothing is merged), the
  fix is a new row and a relink by hand. A variant the rule does not take ("Jo Walton" beside
  "J. O. Walton", an accent, initials in a name written all in capitals: "CG DREWS" beside
  "C.G. Drews") still makes a second row. Two concurrent first inserts of two spellings of one
  new author still make two rows (the unique index is on `lower(name)`). Rows that already
  exist in two spellings are not touched by persist.
- **Executed**: locally the unit suite and, against a throwaway `pgvector/pgvector:pg16`, the
  db_integration suite of this tool (CLI dry run → remove-links → dry run → apply; drift,
  operation flip, re-scout lock, edited report, `gs://`). Not run against prod: the owner's
  main session runs the audit read-only; apply waits for owner approval and the end of the
  running catalog re-scout.

### ADR-083: Open Library is the third catalog source; a stored ISBN is cross-checked at a second source, and one no other source can speak to is kept (2026-12-13)

**Context:**
- GH #201, after ADR-075 (#145/#197): a record that is not the book asked for is discarded
  whole, so a book both Hardcover and Google Books get wrong is "not found", and an ISBN is
  trusted on one source's word. The #145 repair sees only ISBNs shared by two works; a wrong
  ISBN on a single work is invisible to it.
- Open Library, checked 2026-12-13 (https://openlibrary.org/developers/api,
  https://openlibrary.org/dev/docs/api/search, https://openlibrary.org/dev/docs/api/books and
  live responses recorded in `test/data/open_library`): free, no key; one search doc per
  work; editions listed per work with a language each (often absent) and a free-text
  `physical_format` (often absent, never seen on an ebook). Unidentified clients get 1
  request a second, clients whose User-Agent names the application and a contact email or
  phone number get 3; violations "may result in aggressive rate limiting or blocking".
  Edition data is messy: "Cinder 6-Copy Floor Display" and "Cinder: Chapters 1-5" sit under
  the novel's work, one ISBN-13 is 12 digits, and the work "Mistborn" has a median of 1712
  pages (omnibus editions filed under it).

**Decision:**
- **`scouts/open_library.OpenLibraryScout`**, an `APIScout` with `catalog_record` True, is
  registered third (after Hardcover and Google Books) in the fast, format-completion and
  Flow-1 managers; never in the deep pass. Its record goes through `judge_record` like the
  others. Requests: `GET /search.json?title=&author=&fields=&limit=10` (title through
  `search_title`), then `GET /works/{id}/editions.json?limit=50` for the chosen work.
  Selection uses `candidate_rank`. What it supplies: title, subtitle, authors, the year of
  first publication, and from ONE edition the ISBN, page count (an integer 1-99,999) and
  description, and its publication date only when it is a real ISO date (an ISO-shaped
  non-date such as "2012-02-30" would fail the write every time). The edition must be in the
  medium asked for, not explicitly non-English (a missing language is allowed behind an
  explicit English one), not a derivative; an edition with an English-group ISBN ranks first,
  but one without can still be chosen and supply its pages and date (its ISBN is then
  blank). Its title must EQUAL (`title_tier` DIRECT) the
  title asked for (as asked or as searched) or the work's: a subtitle match is not enough,
  since "Saga: Volume 2" filed under the work "Saga" would carry its ISBN past the guard,
  which sees only the work's title (Codex review, PR #216).
  No genres (subjects are free text such as `nyt:young-adult=2012-01-22`), no median page
  count.
- **Identity and pace come from configuration, together** (owner decision, PR #216 review):
  `open_library.identity()` reads `OPEN_LIBRARY_CONTACT` and returns the User-Agent AND the
  interval as one value, which the process-wide `_Gate` (thread-safe) carries and the scout
  sends. Set to a plain email address: `Shelfwright (https://shelfwright.app; <contact>)`
  (the docs ask for the application's name and a contact email; their example is
  `MyLibraryApp (contact@example.org)`) at 3 requests a second (0.34 s apart, a little under
  the allowance). Unset, empty, or anything that is not a plain address (spaces, commas,
  parentheses, line breaks): `Shelfwright (https://shelfwright.app)` at 1 a second, with a
  WARNING that does not echo the value. The address is never written in the repo: deploy.yml
  sets it from the repo Variable `OPEN_LIBRARY_CONTACT` (`|| ''`, so an unset Variable
  deploys the unidentified pace), like `STYLE_SCOUT_MODE`; tests use `example.invalid`, and
  `test_open_library_contact_wiring.py` fails on any real address in the Open Library code,
  tests, recordings or these notes, and on any literal assignment of the variable. A request whose turn
  is more than 2 s away is not sent. A timeout, refused connection, 5xx, 401/403 (a refusal
  of the client repeats on every call), a non-JSON body or an answer slower than 6 s pauses
  every Open Library call in the process for 30 s; a 429 for its Retry-After, bounded to
  1-300 s, default 60. Another 4xx (400, 414: one odd title) fails only that call, so a
  retried import row cannot silence Open Library for everyone. A failed call is
  `SourceUnavailableError`; a call never sent (no turn, or paused) is its subclass
  `SourceSkippedError` (`scouts/errors.py`). Either way the search returns nothing (or the
  work without an edition). Open Library's requests are never resent on a 5xx (a resend would
  go out at once, outside the pacing).
- **Light requests** (`APIScout._send` / `_fetch_json`, new): Open Library and every ISBN
  lookup use a session with one retry of a refused connection (and, for Google Books, of a
  5xx; urllib3 sends the first retry at once), none of a slow read or a 429, timeouts
  (3.05 s connect, 5 s read). The existing search requests (`_make_request`, four attempts of
  10 s) are unchanged. `_send` is the one network seam for these; `test/conftest.py` makes
  it fail like a refused connection outside `live`/`api_dependent` tests (the Hardcover and
  Google Books searches are not covered by it) and gives live tests a production-paced gate.
- **Contributors are de-duplicated per person** in the merge (all sources): one entry per
  role for a name's words ignoring case, accents and punctuation (`record_guard.person_key`).
  Open Library writes "R. F. Kuang" where Hardcover and readers write "R.F. Kuang"; before,
  persist would have created a second author row and link. A contributor whose name is not a
  non-empty string is skipped (it would raise in the merge, outside the per-scout guard).
- **ISBN cross-check (`scouts/isbn_check.cross_check`, called at the end of
  `ScoutManager.enrich`)**. The candidates are the English-group ISBNs of the accepted
  records, in source priority order:
  - two sources supplied the same ISBN: AGREED, stored, no lookup;
  - otherwise a source that did not supply it looks it up (`lookup_isbn`; Open Library first
    by `search.json?isbn=`, then Google Books by `volumes?q=isbn:`, which must list the ISBN
    among the volume's identifiers; Open Library's answer counts only when one of the
    work's listed editions holds the ISBN, since a work's title can be any edition's
    language). Its record is judged with `judge_record` against the title asked for AND the
    titles of the accepted record that supplied the ISBN (its title and alternative titles:
    asked "... the Sorcerer's Stone", Hardcover's accepted record and every other source call
    the UK ebook "... the Philosopher's Stone"), each as given and as searched (without a
    Goodreads parenthetical); the kindest verdict stands. Accepted: CONFIRMED, stored.
    Refused for every one of those titles as another book's title or as a derivative:
    REFUTED, dropped (WARNING), and the next candidate is checked. A lookup source's edition
    titles are noisier than search records (adversarial review, PR #216), so: a note about a
    bonus excerpt or preview is removed before judging ("Red Rising: With Bonus Excerpt"),
    and an "another title" refusal is not a refutation when a part of the found title around
    a colon equals a part of one of the book's names, or a possessive precedes it, with the
    same numbers ("The Lunar Chronicles: Cinder", "The Final Empire: Mistborn Book One",
    "Frank Herbert's Dune"; never "Beware of Chicken 2" for "Beware of Chicken");
  - **no other source has a record, none answered, the budget ran out, or the answer is not
    evidence of another book (the same title with other listed names: a pen name, "Casual
    Farmer" for "Casualfarmer", a translator alone; a weak subtitle match): UNCONFIRMED, and
    the ISBN is stored** (INFO line), exactly as before this check. Owner-facing reasoning: every such ISBN already passed ADR-075 (an
    accepted record, an English edition of the medium asked for, an English registration
    group); Open Library lacks many current ebook and audiobook ISBNs, and dropping on
    silence would blank them for no evidence that they are wrong.
  - At most 2 lookups per enrichment (`MAX_LOOKUPS`). Hardcover does not look ISBNs up.
    Google Books is not asked about an audiobook's ISBN (it holds no audiobooks; the lookup
    would only spend its quota), so an audiobook ISBN gets at most the Open Library lookup.
    When Open Library SKIPPED a lookup (its pacing had no turn, or it is paused), no further
    source is asked about that ISBN: otherwise every lookup of a bulk import would land on
    the Google Books daily quota, which the fast pass's own searches need. Google Books is
    asked after Open Library only when Open Library answered with no record or no verdict,
    or a single call failed, or the ISBN came from Open Library.
- **No migration, no new dependency** (the repo's `requests`). The confirmation status is
  not stored; the log lines are the record.

**Calls and latency per book** (fast pass, completion pass, and each discovery the
Librarian enriches in a chat turn, which runs the fast pass for 2-3 books one after another):
- Open Library scout: 2 requests when a work is found, 1 when not.
- Cross-check: 0 when two sources agree; else 1 (Open Library) or 2 (see above for when
  Google Books is the second; never for an audiobook, never after an Open Library skip).
- So 2 to 4 extra requests: up to 3 to Open Library, up to 1 extra against the Google Books
  daily quota.
- Typical, measured warm: 0.2-0.5 s per Open Library request, and the 1-a-second pacing
  spaces one book's search, editions and lookup at least 1 s apart, so about 1.2 s added
  without a lookup and 2.2-2.5 s with one. One cold first search took 17 s (cause not
  identified).
- Worst cases, by arithmetic (not measured): one Open Library call up to about 15 s (2 s
  wait for a turn, a 3.05 s connect retried once, a 5 s read); a Google Books lookup about
  13 s (5 s read, an immediate 5xx retry, 3.05 s connect, 5 s read). A failure or an answer
  over 6 s pauses Open Library for 30 s, so its later calls cost nothing, but answers just
  under 6 s never pause: a degraded Open Library can add about 18 s per book. Worst case per
  enrichment about 28 s, within Cloud Run's 300 s request timeout and the Cloud Tasks
  deadline. A response that keeps trickling bytes is bounded only by the 6 s pause after it
  completes (the read timeout is per read).

**Alternatives considered:**
- Drop an ISBN no second source confirms -> rejected: silence is not evidence, and it would
  blank most ebook ISBNs (Open Library rarely records ebook formats).
- `GET /isbn/{isbn}.json` for lookups -> not used: it redirects to the edition and names
  authors by key only (a second request per author); `search.json?isbn=` returns the
  edition, the work and the author names in one.
- A third call for the work's description (`/works/{id}.json`) -> not done: the budget is
  already 2-3 Open Library requests per book under a 1-a-second pace.
- A dedicated client package (`internetarchive/openlibrary-client`, `olclient`) -> not added
  (no new dependency without the owner). Pros: maintained by Open Library, typed models.
  Cons: geared to editing records (login, writes), extra transitive dependencies, and the
  three read calls used here are plain JSON GETs that `requests` already covers.
- Judge the record's work title only for lookups -> rejected: an excerpt edition filed under
  the novel ("Cinder: Chapters 1-5") must be refuted, so the edition title is judged and the
  work title only answers as an alternative title.

**Consequences / residuals:**
- **Only the ISBN** of a refuted candidate is dropped; the rest of that record (page count,
  dates from the same edition) passed the record guard and stays.
- The cross-check does not check the medium: an ISBN confirmed as this book's may still be
  another format's edition (the scouts' own edition rules are the only medium check).
- **Pacing is per process**: two Cloud Run instances can send twice the pace (2 a second
  unidentified, about 6 identified) from different addresses. During a bulk import (import queue 5 at once) many Open Library calls wait out
  their 2 s or are skipped (logged at INFO), so Open Library contributes less and more ISBNs
  end unconfirmed (by design: a skipped lookup does not move on to Google Books).
- **Refutation is title-based and heuristic.** A spelled-out number ("Nineteen Eighty-Four"
  for "1984") is still a refutation, as is "Watchmen: The Graphic Novel" (a listed
  derivative word); a sequel whose title contains the opener's around a colon ("Mistborn:
  The Well of Ascension" for "Mistborn") is not, and stays unconfirmed. Dropping an ISBN is
  the safe side (ADR-075: blank is safe), keeping a wrong one is the status quo.
- Open Library's work records can be omnibus or stub duplicates under the book's title
  (live: "Mistborn"; several "The Trial" works); the guard cannot tell. Open Library is third
  in priority, so this matters only when the first two sources have nothing for a field.
- ISBN-10-only editions are not converted to ISBN-13.
- **Not built**: re-checking existing catalog ISBNs (keeping the one correct owner in each
  shared group, finding a wrong ISBN on a single work). The lookup and judge are reusable for
  such an operator tool; it needs a plan -> report -> apply workflow (CLAUDE.md rules 6-7).
- The web-search fallback (part 3 of #201) is not part of this decision.

### ADR-084: The web-search fallback identifies a book the catalog sources missed, retries them with the corrected names, and creates a book from the web record only past a structural verification bar (2026-12-13)

**Context:**
- GH #201 part 3. After ADR-075 (#145/#197) a book that every catalog source misses, or whose
  every record the guard throws out, is "not found": a misspelled title, a small indie book,
  a very old one. ADR-083 added Open Library as a third source; this is what happens when all
  three miss.
- Evidence from 2026-12-11 (#201): asked a plain factual question, the grounded model
  searched and answered correctly for books released after its training; asked to fill a
  form, it did not search at all. Risks named in #197: invented numbers, the model echoing
  the title it was given.
- Grounded calls share gemini-2.5-flash's 1,500-a-day free allowance with production
  enrichment and the catalog style re-scout (~1,200 a day until about 2026-12-15).
- Owner decisions (2026-12-13, #216 follow-up): (a) a switch, off by default, with its own
  daily cap of about 25 searches, also counted in the shared grounded budget; (b) a marker
  column on the work; (c) NEVER create a book from what the reader typed alone: the search
  identifies the book and corrects its names, the catalog sources are retried with them, and
  only a confident web identification ever creates a book.

**Decision:**
- **When it runs**: in the fast pass (`two_phase.enrich_fast`, so every entry point: add
  book, To Read save, import row, the Librarian's tool), only after the catalog tier returned
  nothing, whether it found nothing or the record guard discarded everything. Never in the
  completion pass, the deep pass or the Flow-1 ETL.
- **Gates, in order** (`enrichment/web_fallback.rescue`): `WEB_FALLBACK_MODE=on` (repo
  Variable via deploy.yml, `|| 'off'`); `budgets.enrichment_allowed` (the shared per-user and
  global grounded budget); a provider that reports its searches (Gemini; the Claude backend
  leaves no grounding record, so the fallback does not run there); the daily cap
  (`WEB_FALLBACK_DAILY_CAP`, default 25): `reserve` counts today's (UTC) rows of
  `web_fallback_searches` under a transaction-scoped advisory lock and inserts a `pending`
  row, so concurrent passes cannot overrun it. Failing any gate: "not found", as before.
- **The search** (`scouts/web_identify.py`): one grounded RESEARCH call, a plain question
  about the typed title and author that says they may be misspelled, asks for the exact
  title and author as published, the first year, genres, a short description and which kinds
  of sites list it, and ends with a `VERIFIED: true|false` line. It never asks for an ISBN or
  a page count. Then one EXTRACT call without search turns the note into JSON (found, title,
  author, year, up to 5 genres, description). The queries and sources are read from the
  provider's grounding record, never from the model: on the Gemini API each source's page
  `title` is its domain (the API docs' example; `GroundingChunkWeb.domain` is documented as
  not supported there), and the URI is a redirect, so `grounded_llm.GroundedAnswer` (URIs
  only) cannot give domains; `GeminiWebSearch` makes its own call and reuses grounded_llm's
  helpers, including usage metering, without changing that module. 1 grounded + 1 ungrounded
  call per search.
- **One retry when the provider records no search** (grounding record absent or empty, or no
  query): the same question again with the exact search to run named in it
  (`"{typed title}" {typed author} book`, `web_identify.retry_prompt`), the discriminator's
  pattern. The retry is a second grounded call, so it takes a second cap slot: the cap counts
  SEARCHES (one `web_fallback_searches` row per grounded call), the first row is marked
  `retried`, and the retry's row carries the outcome. No slot left, or the cap unreadable:
  no retry. Only the answer that was searched is extracted. At most 2 grounded calls per
  lookup.
- **IDENTIFIED** (may the found names be used): the provider records a search (grounding
  record present, at least one query); the extraction found one book with a title and an
  author; it is not a derivative (the guard's list); and the found names are a plausible
  correction of the typed ones: each title matches by the guard's title rule or is within a
  0.75 similarity ratio of the typed one (folded), and the author matches by the guard's
  author rule or within 0.75. "The Hobbit" for a typed "The Wumple", or "Children of Dune"
  for "Dune", is another book and is not used. Neither is another volume: when the typed
  title holds numbers (spelled-out ones to twelve included), the found title must hold the
  same, checked before the similarity ("Dungeon Crawler Carl Book 4" is never "... Book 3",
  "Beware of Chicken 2" never "Beware of Chicken"; Codex review, PR #221). Without it the
  catalog retry would run under the wrong volume's names, past the guard, which compares
  against the corrected request.
- **A failure after the search is "not found" or a miss, never a 500** (Claude review, PR
  #221): the catalog lookup by the corrected names raising records `error` and returns not
  found; the catalog retry raising counts as a miss, so the verification bar decides.
- **Identified, then** (in order): the found names are looked up in the catalog (the book may
  already be there under its real spelling: returned, nothing written); else the catalog tier
  is RETRIED with them (skipped when they equal the typed names, which just missed); a record
  it accepts is persisted as a normal book under the found names, through the same record
  guard and ISBN cross-check (ADR-075/083 untouched). This is the spelling-fix path.
- **VERIFIED** (may a book be created from the web record alone, when the retry missed too):
  identified, and every one of:
  1. the echo guard: a search query contains the typed title (folded, without a series
     parenthetical): the model searched for what the reader typed;
  2. at least 2 distinct web SITES among the provider's sources (subdomains and `www.` count
     once; `amazon.co.uk` is one site);
  3. at least one is a book-specific source (`web_identify.BOOK_DOMAINS`: retailers, library
     and union catalogues, reader databases and review sites, the large publishers). A forum
     or social post never is; an indie book's own author or publisher site counts toward the
     two sites but not as this source;
  4. the research note names the found title and the found author;
  5. the note's last `VERIFIED:` line says true.
  The bar is checked from the provider's record and fixed text, so each clause is a unit
  test that takes it away from an otherwise passing case.
- **What a verified record stores**: the found title and author, description, up to 5 genres
  (through the usual genre cleaning) and the first year, where found; never an ISBN or page
  count. The work gets `works.metadata_source = 'web_search'` (migration `6878bf489d84`).
- **Every search is a row** of `web_fallback_searches` (searched_at, outcome, work_id; no
  title or author; one row per grounded call), outcome one of `pending | not_identified |
  existing | corrected | created | insufficient | error | retried`. The outcome is written in the same transaction as the book
  (corrected/created/existing) or in a short session (the others). A search that died
  mid-way stays `pending` and still counts against the cap.
- **The deep pass knows**: an empty deep pass on a work with the marker is final (200
  `empty_web_identified`), not retried. A book no catalog source has is exactly the one the
  trope scout cannot place, and the normal empty-pass path would buy up to 8 more paid deep
  passes for the same empty answer.
- **Rule 11**: `Work.metadata_source` is `deferred`, has a `FetchedValue` server default (no
  DDL default; the ORM leaves it out of an INSERT when unset) and the Work mapper has
  `eager_defaults=False` (otherwise an INSERT would `RETURNING` it). So every load and insert
  of Work works against a database that has not run the migration;
  `test_web_fallback_db.py` drives the fast pass, an entity load and an empty deep pass at
  `d0e1f2a3b4c5`. Only the fallback writes the column or the table, and it is off by default.
  The deep pass's marker read (`api/internal._is_web_identified`) treats an undefined column
  (SQLSTATE 42703: no migration, so no marked work) as unmarked, so an empty pass still reaches
  its bounded retry handling; any other database error propagates (Claude and Codex review,
  PR #221). The migration is
  still applied BEFORE merge (ADR-058). Its id is random (`6878bf489d84`); it sits on #218's
  `d0e1f2a3b4c5` (re-pointed from `b8c9d0e1f2a3` after #218 merged), so history is one line.

**Cost and latency:**
- Per affected work: 1 grounded call, 2 when the first is not recorded as a search (counted
  in the 1,500/day free allowance and in
  `enrichment_allowed`'s usage rows) + 1 ungrounded extraction, and on a spelling fix one
  more catalog tier run (2-4 HTTP requests, no model call). At most 25 searches a day by
  default, retries included, so at most 25 grounded calls a day.
- Added time, by estimate (no live call was made): a grounded call is typically several
  seconds and can be 10-20 s, the extraction a few seconds, a catalog retry about 2-3 s.
  The interactive POST /books waits for it; Cloud Run's request timeout is 300 s.

**Alternatives considered:**
- Create the book from the typed names when the search is unsure -> rejected (owner): a typo
  would become a catalog entry.
- Read domains from `GroundedAnswer.source_uris` -> impossible on the Gemini API (redirect
  URIs). Resolving each redirect -> one more HTTP request per source, for what the grounding
  record already says.
- Count the cap from `usage` rows -> they do not say which feature made the call. Count it
  in-process -> two instances double it and a deploy resets it. A small table it is; it also
  answers "how often does the fallback help" from its outcomes.
- Ask the model for structured JSON while searching -> on 2.5 Flash a schema-bound answer
  comes back without the grounding record (ADR-080), so the research is prose and the JSON a
  second, unsearched call.
- Fire only when every record was discarded, not when nothing was found (#201's first
  wording) -> changed by the owner: the spelling-fix path is the main value, and a typo is
  exactly the "nothing found" case. The verification bar, not the trigger, keeps typos out.

**Consequences / residuals:**
- **Off until the owner turns it on** (after the re-scout). Setting `WEB_FALLBACK_MODE=on`
  needs the migration applied first.
- **Heuristic bounds**: the 0.75 similarity can refuse a heavily misspelled title (the book
  stays "not found") and accept a near-twin title by the same author (a sequel named almost
  alike; the catalog retry and its guard then decide, or the bar does). The book-domain list
  is a list: a legitimate small-press listing elsewhere does not satisfy clause 3.
- **The model can still be wrong about details** of a created book (year, genres,
  description); those come from its note, not a catalog. The marker says so. Names are
  checked against the note and the sources' sites, not against each page's content.
- **Page titles as domains** was confirmed live (below). A provider change that puts real page
  titles there would make `source_domain` fall back to the URI host, which is the redirect,
  so clause 2 fails closed (not found, never a wrong creation).
- A search the process loses mid-way (a killed request) stays `pending` and costs a slot.
- The fallback runs only in the fast pass; a work already created is never re-identified.

**Live trial 2026-12-13** (owner-approved; run by the coordinator with
`scripts/web_fallback_trial.py`, 5 titles, 5 grounded searches + extractions, before the
retry existed):
- Confirmed: on the Gemini API every grounding chunk's `web.title` is the source's hostname
  and `web.domain` is None, so domains are read from the title as built.
- Misspelled famous book ("The Wey of Kings" by "Brandon Sandersen"): identified, verified,
  corrected to The Way of Kings by Brandon Sanderson; its first query was the typed spelling,
  so the echo guard passed.
- A very old book (Clara Vaughan, R. D. Blackmore, 1864) and the control (Project Hail Mary):
  verified.
- A web serial (Worm, Wildbow): identified, not verified; the model wrote VERIFIED: false
  because it is a web serial, not a published book. Accepted.
- An invented title: not identified, but because the grounding record was ABSENT (the model
  never searched), not because a search found nothing. A real obscure book would have been
  lost the same way, so the one retry with an exact query was added (above).

### ADR-085: Proposed style tags are decided by a grounded-research + ungrounded-decision discriminator, logged append-only, live at once and reported weekly; `performance_type` is closed (2026-12-13)

**Context:**
- Scouts propose a new tag for a pick-several field when no approved tag fits; a proposal is
  linked at once and invisible until accepted (ADR-076). 43 proposals were waiting on
  2026-12-13 (e.g. tone "Serious", "Cozy", "Emotional Intense"; style "Atmospheric", which is
  an approved TONE tag; narrative_structure "Ensemble Cast", an approved PERSPECTIVE tag).
- Owner decisions of 2026-12-13: the digest is weekly; an accepted tag goes live right away
  (readers see it, the next classify prompt offers it) and the owner removes afterwards;
  `performance_type` is closed to proposals, completed with Multicast, Dramatized, AI
  Narration and Abridged, maximum 4.
- The discriminator compares a proposal ONLY with the vocabulary (the approved tags of its
  field, plus exact, spelling and alias lookups). Legacy free-text styles are never a
  comparison target; they are sample inputs for tests and the trial.

**Decision:**
- **Two calls per proposal** (`style_vocab/discriminator.py`): a GROUNDED factual question
  ("how do reviewers use the term X about how books are written?"), line format, no tag list,
  no field, no JSON; then an UNGROUNDED decision call that sees the field, its approved tags
  and definitions, the lookups, the nearest approved tags of the same field by embedding
  distance, and the research note, and answers one JSON object (accept / alias / reject,
  reason, definition or alias target). Why not one call: the first style trial found that a
  prompt that looks like classification stops the search firing, and ADR-080 found that on
  gemini-2.5-flash a JSON answer comes back with no grounding record, so a single call could
  have neither the full field context nor a provable search. Prompts are versioned files
  (`discriminator_research`, `discriminator_decide`, ADR-079).
- **Evidence from the provider, checked in code.** The research answer is read with the
  scout's own `generate_with_grounding` and `parse_research_note`, unchanged. Deferred (tag
  stays proposed, logged `deferred`, retried after 3 days): no search reported, search did not
  fire after one firmer retry, no query containing the term (a note that only restates the
  proposal is not evidence), no verdict line, verified with no sources, an unparseable answer,
  an alias to anything but an approved tag of the same field, an accept on a closed field, an
  accept of a value that looks like a name (the validator's heuristic with the names of the
  entities that suggested it), an accept without `VERIFIED: true`, a call failure. A provider
  outage stops the run. `VERIFIED: false` with a search that ran is evidence of absence:
  enough to alias or reject, never to accept.
- **`service.decide` / `service.remove`** are the only writers of status changes, each in
  one transaction with an append-only log row (`style_vocabulary_decisions`, migration
  `c9d0e1f2a3b4`; a trigger refuses UPDATE/DELETE). Scales are never decided or removed; a
  closed list never gains a tag by decision; an alias target must be an approved tag of the
  same entity and field. Accept makes existing links visible with no re-scout and stores the
  definition (and the embedding when given). Alias re-points links (INSERT ... ON CONFLICT,
  merging a duplicate, evidence winning). Reject and remove without alias keep the links
  unread; the owner's `decide accept` on a rejected tag re-approves it. Remove with alias also
  re-points rows that aliased the removed tag (no chains). The scout records of affected
  entities get their coverage and `thin` recomputed. Affected authors are returned and
  recomputed by the caller, each in its own transaction after commit.
- **Concurrency.** One transaction-scoped advisory lock (namespace 85) serializes every
  decision. Before writing, a decision also takes the entity lock (namespace 72) of every
  entity that links the tag, in one order (works, authors, narrators, editions, by id): the
  lock a scout store holds while it rewrites an entity's links, so a decision and a store on
  one entity run one after the other. Links move in one statement per table (DELETE ...
  RETURNING feeding INSERT ... ON CONFLICT), so a link committed meanwhile is never deleted
  uncopied. (The adversarial review of PR #218 found that the first version, with neither,
  could deadlock with a store, lose a just-committed link, or make a store's insert fail.)
  An entity that did not link the tag when the decision started, whose store planned before
  an alias committed, can still link the old row: `repoint_aliased_links` runs at the start
  and end of each discriminator run. A verdict the service refuses, or a database error
  after one retry, is logged as `deferred` and the run goes on. One discriminator run at a
  time (session advisory lock).
- **Research v2 (after the 2026-12-13 prod trial).** v1 ("report how reviewers use the term")
  fired a search on 24 of 67 calls; 19 of 43 proposals, mostly short common adjectives, were
  answered "not found" without searching, even after one generic retry. v2 opens with the exact
  query ("Run this web search first: \"{term}\" book review writing style"), asks for quotes
  from the pages, and states VERIFIED as "true only if your searches returned a page". Up to
  two retries (`RESEARCH_RETRIES = 2`), each prepending `discriminator_retry_search` with a
  different exact query. Every miss is kept in the evidence with its grounding record (absent /
  empty), which v1 coerced to `search_queries == []` either way. Safety rules unchanged.
- **Decide v2 (owner, after the v2 re-trial).** A term that is also a genre name or names a
  feeling may be accepted in a tone-like field when the evidence shows reviewers using it for
  how the book is written or its tone; it is rejected only when used solely as a genre label,
  a plot element or praise (Gothic is a tone; Cozy and Heartwarming were wrongly rejected as
  moods; Engaging and Bold rightly rejected as praise). Alias only when reviewers use the two
  terms interchangeably, same quality and strength ("related", "close", "a kind of" is not
  enough): Ornate Prose -> Flowery Prose and Spare -> Minimalist stay aliases; Whimsical ->
  Playful and Serious -> Earnest were wrong. v1 kept in `prompt_files/history`.
- **The classify and memory prompts read the database's vocabulary** (`load_vocabulary`, read
  per subject by deep enrichment and per entity by the re-scout). With the seeded tags they
  render byte-identically to the seed constant (golden tests, unit and db_integration).
- **`performance_type` closed** (`StyleField.closed`): the prompt says "a closed list: never
  add a tag of your own", the validator refuses a new value (`closed_field`), `store_scout`
  drops a stale proposed row there, `decide` refuses accept. Migration `d0e1f2a3b4c5` adds the
  four tags (approving in place a proposed row with the same key) and rewrites Dual Narration
  to "Two narrators split sections by viewpoint." "AI" joins the validator's acronyms.
- **Weekly digest** (`style_vocab/digest.py`) to `ACCESS_REQUEST_NOTIFY_TO` through
  `access/mailer.py`: accepted (with definition, reason, entity count), aliased, rejected,
  removed, re-approved, deferred counts by reason, proposals waiting. Window = from the end of
  the last digest that was SENT (`style_vocabulary_digests`) to now; a failed send records
  nothing; no decisions, no email. The digest holds the decision lock while it reads, sends and records,
  and every decision takes its time from the DATABASE clock after that lock, so a decision
  can never commit into a window already sent (found in review of PR #218).
- **Jobs** (`infra/12-style-vocabulary-jobs.sh`): `style-vocab-discriminator` (daily 03:00
  Pacific, `run --max-grounded-calls 50`) and `style-vocab-digest` (Mondays 08:00 Pacific),
  triggers created paused, no retries, own least-privilege SAs, mail settings copied from the
  live service at setup time; deploy.yml moves both to each verified image.

**Alternatives considered:**
- One grounded call with a line-format decision: rejected for the trial-1 finding above.
- Recompute every author inside `decide` (the plan's wording): rejected; holding every
  author's lock in the decision's transaction widens the lock set for no gain. Only the
  affected authors are recomputed, after commit.
- An accept waiting for the digest: rejected by the owner (live at once, remove afterwards).

**Consequences / residuals:**
- A scout record does not record the vocabulary its prompt offered; the decisions log's
  timestamps reconstruct it.
- Between an alias and the next run's sweep, a link a concurrent store wrote to the old row
  is not read on that one entity.
- A digest whose send succeeded but whose record did not commit is sent again next week (a
  duplicate preferred to a lost week). The digest holds its session open during the SMTP send
  (bounded by a 60 s wait).
- The name check at accept is a heuristic over at most five linked entities' names.
- The cost per proposal is an estimate (runbook §9) until the first run's token counts.
- A decision holds one advisory lock per entity linking the tag until it commits; removing a
  seeded tag carried by thousands of entities needs that many lock slots
  (`max_locks_per_transaction`). Fine for proposals, which have a handful of links.
- Migration d0e1f2a3b4c5's approve-in-place of a proposed row with a new category's key
  writes no decisions-log row and does not refresh those editions' coverage (few rows; the
  next scout fixes coverage).
- The Analyst's prompt (`agents/prompts.py`, PR B) still lists the SEED's book tags: it is a
  module constant built at agent construction, and making it read the database touches the
  recommendation mesh. An accepted tag is still reachable from a reader's request through the
  search tools' nearest-tag mapping. Follow-up, not in this PR.
- A proposal the model can never settle is retried every three days (about two grounded
  calls each time) until the owner decides it by hand.
- Web pages reach the decision call through the research note; a page written to push a term
  could get it accepted. The checks bound what can be accepted (in use per the search, not a
  name, a one-line definition); the weekly digest and `remove` are the backstop.

**Amendment (2026-12-14): every approved tag gets an embedding.**
- **Found on prod** after #218 went live: 7 approved tags had no `style_vocabulary.embedding`.
  Cozy, Gothic and Whimsical were accepted by hand with `decide accept`: the command line
  passed no embedder, so `owner_decide` never embedded (and with one it embedded before the
  decision, from the typed name, raising on failure). The four `performance_type` tags were
  inserted `approved` by migration `d0e1f2a3b4c5`, which cannot call an embedder. The
  discriminator's own accepts were embedded (it embedded before `decide` and passed the vector
  in) but a failed embedding was swallowed silently. One unembedded approved BOOK tag makes
  `reads.book_tag_embeddings_complete` false, so every free-text style request goes unmapped
  until something fills it. The owner backfilled the 7 by hand.
- **Decision: embed after the accept commits, from the stored row; approve and warn on
  failure.** Both accept paths (the run's `_apply`, the owner's `owner_decide`) call
  `tag_embeddings.fill_missing(ids=[tag])` once `service.decide` has committed. It builds the
  text from the stored row (canonical name, the definition as `decide` cleaned it), so the
  vector is byte-for-byte what `scripts/embed_style_vocabulary.py` would store, and writes
  through the same `store_tag_embeddings`. Not inside `decide`: `service` never calls an
  embedder, and no embedding call is made with a session open (GH #123). The `decide` CLI now
  builds the default embedder for an accept (metering captured, as the embed command does).
- **Why approve-and-warn, not fail the decide.** The decision is the expensive,
  non-reproducible part (two to four model calls for the discriminator, the owner's judgement
  for a hand decision); the embedding is a derived cache that three idempotent paths can fill
  later (the next run's safety net, the embed command, the search tools' first-use fill for
  book tags). Failing the decide would re-buy the model calls three days later (a refused
  verdict is logged as deferred) or block the owner on an embedding outage. A failure is never
  silent: `fill_missing` logs a warning naming each tag; the run prints a `WARNING` line,
  counts it in `accepted_without_embedding` and its summary; `decide` prints a `WARNING` with
  `python scripts/embed_style_vocabulary.py --apply`; the exit status is unchanged (the
  decision stands). After the first failed call the embedder is not called again in that fill.
- **Safety net.** Each discriminator run, after the alias sweep and before any proposal,
  embeds every approved tag still without one (`fill_missing` over all tags) and reports the
  count (`tags_embedded`, `tags_left`; a dry run reports what it would embed, making no call).
  This catches a failed accept-time embedding and tags a migration inserted, within a day,
  at the cost of a handful of embedding calls when there is anything to fill (none otherwise).
- **Re-approval with a new definition.** `decide accept` that stores a definition different
  from the row's, with no embedding given, clears the stored vector: it described the old
  text, and `store_tag_embeddings` never overwrites. The post-commit fill then embeds the new
  text. Re-approval with the same (or no new) definition keeps the vector and makes no call.
- **Migrations.** A migration that inserts or approves tags must be followed by
  `python scripts/embed_style_vocabulary.py --apply` (runbook `style-rescout.md` §9); the next
  daily run fills them anyway. A migration that rewrites a definition must also set that row's
  `embedding` to NULL, or the backfill keeps the old vector.
- **Residuals.** Between the accept's commit and its fill (well under a second; a day if the
  embedder is down) an approved tag has no embedding; for a book tag that is the window in
  which free-text style requests go unmapped, as before. A store is guarded only by
  `embedding IS NULL`, not by the definition the vector was built from: if a fill reads a tag,
  and while it embeds the owner removes it and re-approves it with a NEW definition, the
  fill's vector of the old text lands and the owner's own fill then finds nothing to do. It
  needs two owner commands inside one embedding call; `decide` prints `embedding already
  stored` in that case, and NULLing the row lets the next run re-embed it. `d0e1f2a3b4c5` rewrote Dual
  Narration's definition without clearing its embedding; if the tag was embedded at the PR B
  deploy (the 151-tag backfill, before that migration), prod's vector describes the old
  definition. Not verified against prod. Impact is small (an `edition` tag: read only by the
  discriminator's neighbour distances on a closed field). Refreshing it is a prod write: NULL
  the embedding with the owner's approval and the next run fills it.

### ADR-086: Narrator and edition research opens with an exact Kirkus search, retries name an exact search, and the re-scout can target thin entities scouted with an older research prompt (2026-12-13)

**Context:**
- GH #214. Narrator and edition style profiles come back thin far more often than books:
  after the catalog re-scout so far, 64 of 82 narrators and 106 of 130 audiobook editions
  with records are thin, and no narrator or edition record's queries or note mention
  AudioFile or Kirkus. `research_narrator` v1 only lists AudioFile among places to look.
- AudioFile Magazine reviews the performance, not the story. Kirkus Reviews bought it in
  January 2026. Checked 2026-12-13: `audiofilemagazine.com` review and narrator URLs return
  301 to a generic `kirkusreviews.com/discover-audiobooks/` page, and the reviews live at
  `kirkusreviews.com/audiobook-reviews/<author-slug>/<title-slug>/`, titled
  "by <author> ; read by <narrator> ‧ RELEASE DATE: ..." with a body about the narration.
  Google still indexes old AudioFile URLs with snippets. Narrator names link to
  `/author/<slug>/` pages on Kirkus; no narrator page or search URL was found.
- On 2.5 Flash a prompt that opens with the exact search fires it far more often (the
  discriminator trial, PR #218: about 36% to 64% of calls), and a retry naming an exact query
  recovered most misses. The generic review retry's example is a book's writing.
- 2.5 Flash cannot combine an enforced JSON schema with search (ADR-080): the line format stays.

**Decision:**
- `research_narrator` v2 and `research_edition` v2 open with `Run this web search first:`
  `"read by {name}" Kirkus audiobook review` (narrator) or
  `Kirkus audiobook review "{title}" {authors} read by {narrators}` (edition), then ask for
  at least one general listener-review search, say where AudioFile's reviews now live, and
  ask for short quotes from the pages beside the findings. For narrators the style points,
  the identity line, the verdict footer and its rules are unchanged. For editions the
  casting point also names two narrators, three or more narrators, an audio drama and a
  synthetic or AI voice, and an `Abridged` point reports only an abridged recording (nearly
  every listing says "Unabridged"; as a finding it would stop the review retry). The JSON
  twin `research_edition_json` v2 lists the same points.
- `research_retry_narration` v1 replaces the two generic retries for narrators and editions:
  one instruction naming an exact search, a different one on each missed call
  (`search.<entity>.<call>`), and a review search after a verified note with no findings
  (`reviews.<entity>`). Books and authors keep the generic retries. The evidence gate (the
  provider's search record, `VERIFIED`, sources) is untouched.
- The re-scout plan gains an opt-in reason, `thin_older_prompt`: thin, and the record's
  research prompt version is below the checkout's or unrecorded. With `--only narrators
  editions` it targets exactly the thin audio entities, ignoring the thin interval but not the
  failed-search backoff (a latest attempt that failed outright waits its interval). It is not
  in the default plan or the unattended sweep. A structural reason that was asked for wins.

**Consequences / residuals:**
- The queries are hypotheses until a live trial: whether grounding keeps the quoted phrase,
  whether it reaches Kirkus pages at all, whether `site:` would do better (not used: the
  trials found plain exact queries reliable, and no `site:` behaviour is documented for
  grounding). Records keep queries, not cited domains, so a Kirkus citation is not yet
  measured (#214 item 1).
- An entity that held tags and whose new-prompt attempt found too little evidence keeps its
  old record and version, so a later `thin_older_prompt` plan lists it again.
- An edition with no narrator on record searches "read by unknown", as v1 said
  "narrated by unknown".
- Run the thin re-scout after PR #218's migration: before it, the classifier would propose
  the four new performance types instead of linking approved ones (the migration approves
  such proposed rows in place).

### ADR-087: The legacy style tables are archived, not dropped, until 2027-06-15; tags are the only style data; `legacy` and `both` modes are refused; the archive is a post-deploy migration (2026-12-13)

**Context:**
- GH #72, #82, #178. ADR-076 to ADR-085 built the style vocabulary, its readers, the evidence
  scout, the catalog re-scout and the discriminator. Prod runs `STYLE_SCOUT_MODE=both`, so
  new books still get legacy free-text rows; the readers fall back to legacy rows for any
  work without a `tagged` scout record (ADR-077). The catalog re-scout finishes about
  2026-12-15; the owner then switches to `tags` and the legacy tables retire.
- Owner rules (2026-12-13): never drop the legacy data outright (it is test material for the
  discriminator); archive it with an expiration date, default six months (2027-06-15), one
  constant, recorded in this ADR, a Postgres COMMENT on each table and a GitHub issue;
  nothing drops automatically.
- The four legacy tables: `styles` (free text + a 1536-d embedding), `author_styles`,
  `narrator_styles`, `work_styles` (link tables with foreign keys into `works`, `authors`,
  `narrators` and `styles`). No live table references them. The inventory of every reader
  and writer, before and after, is in the PR description.

**Decision:**
- **Archive by `ALTER TABLE ... SET SCHEMA archive`** (migration `7178d520873c`), not by
  renaming to `archived_*` in the live schema. Names, rows, columns, primary keys, indexes
  and the link tables' keys to `archive.styles` all move unchanged, and downgrade is the
  same statement back. The archive is out of `public`, so the app's metadata, Alembic's
  autogenerate and the schema drift test (which compare the default schema only) never see
  it; renamed tables in `public` would show up as drift and need an exclusion filter. One
  schema is also one obvious thing to drop or export later, and `\dt` stops listing it.
- **The three foreign keys into live tables are dropped**; the archive must not block a merge
  or delete of a live work, author or narrator. Archived rows keep the id they had.
  Downgrade restores them under their original names, adds a key NOT VALID when an archived
  row's owner was deleted meanwhile (the row is kept; new rows are checked) and validates it
  otherwise.
- **Retention**: `RETENTION_UNTIL = date(2027, 6, 15)` in the migration, the one place the
  date is set. Upgrade writes `Legacy free-text style data (GH #72), archived <day>,
  retention until 2027-06-15; drop only with the owner's approval (ADR-087).` as each table's
  COMMENT. GH #223 (milestone "5. Platform upkeep") tracks the drop. No code, job or
  migration drops the tables.
- **Tags are the only style data.** The fallback rule of ADR-077 becomes the tagged rule: a
  work with a `tagged` scout record is read from its tags; any other work has no style. It
  scores nothing on a style request (a style exclusion cannot remove it), lists no style
  tags in `/api/works`, has every field empty in `get_work_details`, and adds nothing to the
  Analysis radar or cloud. The legacy search arms, the legacy exclusion statements, the
  legacy To Read vector, the legacy `get_work_details` shape (and its description in the
  Critic prompt and the Claude tool schema) and the Analysis embedding projection are
  deleted. The Analysis radar no longer embeds anything; the projection's anchors stay in
  `style_vocab/radar.py` for the trial's old-against-new column only.
- **The legacy write path is removed**: the free-text `StyleScout` (deep and Dagster
  managers), `StyleManager`, persist's legacy writes, the legacy narrator-style scout in
  `two_phase`, and the Dagster "informed scouting" read of `Author.styles`. Persist ignores
  legacy style keys in an incoming row.
- **The ORM models go**: `Style`, `AuthorStyle`, `NarratorStyle`, `WorkStyle` and the
  `styles` relationships on `Author`, `Work`, `Narrator`. Nothing needs them: the archive's
  own tests use raw SQL. `test_legacy_styles_retired.py` fails when application code
  imports them, names a legacy table in SQL, or brings back `StyleManager` / `StyleScout`.
- **Maintenance tools** (works merge, contributor dedup, the constraint dedup gate,
  author-credit repair, the concurrent-create audit) no longer read, move or delete legacy
  rows. Between this code's deploy and the migration the legacy link tables are still live
  with their foreign keys, so every apply that deletes a work, author or narrator first calls
  `db/legacy_styles.refuse_if_referenced` and refuses, changing nothing, while a live legacy
  row references one of them. Once archived the check finds nothing. A report written by the
  previous code is refused, not half-applied: works-merge reports holding `copy_link:style:`
  / `drop_link:style:` tokens, dedup-gate reports holding legacy `repoint:`/`delete:` style
  tokens, and author-credit reports of format version 2 (now 3). An orphan author is now one
  with no contributions (a legacy row no longer keeps it), and the gate's survivor choice no
  longer counts legacy links, so a new dry run can differ from an old one.
- **Modes**: `STYLE_SCOUT_MODE` is `tags` (default, also unset or blank) or `off` (the paid
  scout's stop lever, replacing `legacy` in the rollback runbook). `legacy`, `both` and any
  other value raise `StyleScoutModeError`; the API lifespan checks it after the migration
  guard, so a revision deployed with a stale Variable never becomes ready and traffic stays
  on the previous one. deploy.yml's default is now `tags`.
- **Post-deploy migrations (amends ADR-058).** A migration module may set
  `POST_DEPLOY = True`: the code shipped with it does not need it. The guard accepts a
  database behind the head by post-deploy migrations only (a warning names them). The
  archive is the first: its code is deployed on the schema before it, then it is applied.
  The reverse order (ADR-058's usual migrate-then-merge) would leave the old revision, which
  queries the legacy tables on every works list and Analysis page, serving against a schema
  that no longer has them until the new revision is ready.
- **#178 is moot.** There is no live `styles` table to constrain; the vocabulary's
  `uq_style_vocabulary_entity_field_match_key` (ADR-076) is the uniqueness rule for style
  names.

**Alternatives considered:**
- Rename to `archived_*` in `public`: rejected (above: drift, no clean boundary).
- Drop the tables: refused by the owner.
- Keep the models for the archive's tests: unneeded (raw SQL), and a model is an invitation
  to read the archive.
- Migrate before merging, as usual: breaks the old revision during the window (above).
- Deploy with `MIGRATION_GUARD=off`: switches off every check for that revision, not just
  this one; the marker tolerates exactly the named post-deploy revisions.
- Keep legacy handling in the maintenance tools until the migration: dead code a day later,
  and it would keep writing (deleting) legacy rows; the refusal is one statement per tool.
- An unknown mode quietly meaning `tags`: rejected, a typo would start paid scouts; it was
  `legacy` before for the same reason.

**Consequences / residuals:**
- Works with no `tagged` record lose their style on deploy: the coverage check in the
  runbook (`docs/runbooks/style-rescout.md`, "Retiring the legacy style tables") must show
  the catalog covered first. Thin works (not enough evidence) have no style until a sweep
  finds evidence.
- Every reader's radar changes at the switch for readers with untagged works (their legacy
  share disappears).
- Rolling the app back to an image older than this PR after the migration breaks that image
  (it reads the legacy tables): downgrade the migration first (runbook).
- `CREATE SCHEMA` needs the migrating role to hold CREATE on the database; the runbook checks
  it before the migration.
- The COMMENT is written at upgrade time: changing `RETENTION_UNTIL` afterwards changes
  nothing in the database until `COMMENT ON TABLE` is re-run (runbook).
- A post-deploy migration must really be unneeded by its code; nothing enforces that except
  its tests against the pre-state (`test_legacy_styles_archive_db.py` here).
- The style re-scout Cloud Run jobs run whatever image they were last updated to; re-point
  them to this release before the migration if they still run.
- Between the deploy and the migration the dedup gate refuses whole runs whose orphan
  authors or merge losers still have legacy rows, and #217's apply refuses likewise; #217
  therefore runs on the previous image first (runbook step 3).
- **Executed**: see the PR description.

### ADR-088: New tropes are proposed and decided by the style discriminator's machinery in a sibling `trope_vocab` package; existing tropes are approved by the migration; readers see approved tropes only (2026-12-14)

**Context:**
- GH #204 (milestone 3). A scout trope becomes a new `tropes` row in
  `TropeManager.standardize_trope` (persist's enriched branch, called by deep enrichment and
  the Dagster ETL) when no row has its exact name and no row is within cosine distance 0.15
  (similarity 0.85). Nothing reviews it: it is linked and read at once.
- #218 (ADR-085) built a second stage for style tags: a grounded research call plus an
  ungrounded decide call, checked in code, logged append-only, live at once, a weekly digest,
  owner removal. Prod lessons since (2026-12-13/14): research must open with the exact search
  and retry with different exact queries; decide v2's rules on genre/feeling terms and on
  alias strength; no accept without the provider's search record and `VERIFIED: true`; an
  echo guard; a failed check defers for three days; anything approved needs an embedding.
- Trope history (#70, memory "semantic-trope-overcollapse"): genre/mood fallback tags reached
  real tropes through the 0.85 match. The fix routed the fallback writer to exact-name
  `get_or_create_fallback_trope`, and pruned fallbacks identified by GENRE/MOOD MEMBERSHIP
  (`etl/trope_predicate.is_fallback_trope_name`), never by `work_tropes.justification`, a
  sometimes-populated column. Works have no embedding: matching runs on trope (and style)
  vectors, and genre-as-trope fallback rows are a feature that must keep working.

**Decision:**
- **A sibling package, `trope_vocab/`, not a generalised `style_vocab`.** The style service
  is built around fields, scopes, closed scales, five link tables, scout records, coverage
  and author blends, and takes per-entity locks a trope decision never needs; a `kind`
  switch through it would put trope branches in the live style writer. Tropes have one link
  table (`work_tropes`), no fields, and an open list of thousands. What is SHARED, not
  copied: the `Discriminator` class (research loop, retries, outage handling, evidence gate,
  answer checks), now with overridable prompt hooks whose style defaults are the old code
  paths (golden tests pin the style prompts and evidence byte for byte); `research`'s note
  parser; `generate_with_grounding`; `prompt_store` (the trope prompts are versioned files in
  the same folder, under the same manifest and history guard); `outage`; and the digest's
  window/lock/send engine (`style_vocab/digest.run_window_digest`), which the style digest now
  calls with its unchanged subject and body. NOT shared: the decisions log and digest record
  tables (a foreign key cannot point at two tables), the service functions, the run loop.
- **Where the proposed stage goes.** `standardize_trope` step 3 creates the row with
  `status = 'proposed'` (with its embedding, as before). Exact match: an approved or proposed
  row is returned; a rejected row with an alias returns the alias target; a rejected row
  without one is returned (the link is kept and never read, so a re-approval restores it).
  The 0.85 semantic match considers approved and proposed rows, never rejected ones, and
  stays automatic: routing every near-match through a grounded call would multiply the cost
  by the tropes per book, and the over-collapse it caused (#70) was the fallback path.
- **Migration `a4ff97e8b8da`** (down `7178d520873c`): `tropes` gains `status` (NOT NULL,
  server default `approved`), `alias_to` (self foreign key), `decided_by`, `decided_at`,
  `reason`, `created_at` (NOT NULL, default now()); checks on status, decider and alias
  shape; a partial index on non-approved rows. New tables `trope_decisions` (append-only by
  trigger, as `style_vocabulary_decisions`) and `trope_digests`. **Every existing trope is
  approved** by the default, with no log row (`decided_by` NULL = before #204, like a seed).
  The server default stays: the previous revision, still serving between the migration and
  the deploy (ADR-058), inserts tropes without a status and keeps today's behaviour. No
  clean-up of existing tropes in this change (owner question; the trial's `--existing` mode
  measures what one would do).
- **Readers see approved tropes only, writers see all.** Filtered on `Trope.status =
  'approved'`: the display ranking `api/tropes.ranked_tropes` (works list, work detail, To
  Read cards, the Librarian's trope names), the Analysis trope counts, the trope search arm
  (nearest tropes and the ranking select), the negative-trope exclusion, `_vibe_score`,
  `get_work_details`, the trope lift ranking, and the pitch `because_tropes` check. NOT
  filtered, by design: persist's and the enrichment queue's "has a real trope" checks and the
  enrichment sweep (a deep pass that produced only proposed or rejected tropes did produce
  tropes; re-enqueueing it would buy the same proposals again, and an exact hit links the
  same rejected rows), and the merge/dedup tools, which move links whatever the status. A
  work whose real tropes were all rejected therefore shows none and is not requeued; it
  regains them through an owner's re-approval or a manual re-scout.
- **The catalog clean-up tools hold reviewed tropes** (`service.cleanup_held_trope_ids`):
  `trope_backfill` (clean_catalog `--tropes`) never renames, merges or deletes, and the #70
  `fallback_repair` never prunes, a trope that is not approved, that the decisions log
  references, or that another trope aliases. Deleting one would fail on the append-only
  log's foreign key and abort the whole apply (found in this PR's adversarial pass and by
  Codex), and a proposed trope's fate belongs to the discriminator. Nor does it clean an
  approved trope whose cleaned name IS such a trope: its links would move onto an unread row.
- **Fallback genre/mood tropes are kept out of the discriminator structurally.** The fallback
  writer creates rows `approved`, exact name only (#70 unchanged), so they never enter the
  queue. A scout-proposed trope that some linked work holds as a genre/mood fallback (the
  shared #111 predicate over that work's own genres and moods, never `justification`), or
  whose name is a genre or mood ANY work in the catalog carries (the same predicate over the
  catalog's tag set), is approved by the run without a model call, because the fallback
  writer links such names by exact name and a fallback must stay readable for
  genre-as-trope matching. The fallback writer follows an alias on an exact hit, as
  `standardize_trope` does (review of PR #229). A proposal whose letters-only key equals exactly
  one approved trope's ("Found family" / "Found Family") is aliased to it without a model
  call. Both screens are logged as discriminator decisions with their reason.
- **The trope discriminator** (`trope_vocab/discriminator.py`): research v1 opens with
  `Run this web search first: "{term}" trope` and asks for short quotes; retries name
  `"{term}" trope in books` then `"{term}" book review`. Decide v1 shows the proposal and its
  scout description, the spelling and prior-alias lookups, and the 8 nearest approved tropes
  by embedding with their descriptions (the only alias targets), and carries decide v2's
  rules: a term that is also a genre or names a feeling may be accepted when the evidence
  shows it used as a story pattern; alias only when reviewers use the two interchangeably
  ("related, close, overlapping, a kind of" is not enough). Safety unchanged from ADR-085: no
  accept without the provider's search record, a query containing the term, `VERIFIED: true`
  and sources; any failed check or call is a deferral retried after 3 days; an outage stops
  the run.
- **Research v2: compound names (after the 2026-12-14 pre-migration prod trial).** v1 ran
  the whole name as the exact search; on 20 existing tropes the search fired on 10 of 46
  calls (record absent 36) and 12 were deferred, nearly all long compound names ("Dying God /
  Gods Need Prayer Badly", "The Wild Child (Toddler Archetype)"), while short names
  (Cryo-Sleep, Creepy Children's Show) searched and decided. v2 derives search terms
  (`search_parts`: split on "/", parentheticals and a leading "The" dropped, multi-word parts
  first, shortest first), quotes them on the first call and the retries, and keeps one
  fallback of the key words unquoted (`search_plan`). The echo guard is met by a query that
  holds every content word of any part (case, punctuation and filler words aside), through a
  new `shortfall` hook whose style default is unchanged. The decide call (prompt v1
  unchanged) sees the full name, the parts it was searched by, and approved tropes that differ
  only in spelling from a part, which are alias targets too. Research and retry v1 are kept
  in `prompt_files/history` and their golden cases render them. Hardened after an
  independent review: a "/" is a split only when every side keeps two content words
  ("Teacher/Student Romance", "Him/Her" are searched whole), so no single generic word can
  pass the echo guard or VERIFIED; the key-word retry keeps every content word of the first
  part (a 5-word cap made it fail the guard); parts with no letters match nothing; quotes
  and "and/or" connectors are stripped. The re-trial on the same 20 tropes (v2 before this
  hardening): search fired on 17 of 29 calls, 16 decided, 4 deferred.
- **Service** (`trope_vocab/service.py`, the only writer of trope status, the decisions log
  and the digest record): `decide` (accept / alias / reject; the owner may re-approve a
  rejected trope), `remove` (owner; approved -> rejected, optionally with an alias that moves
  the links and flattens aliases), `record_deferred`, `repoint_aliased_links` (start and end
  of each run). One advisory lock (namespace 204) serializes decisions; times come from the
  database clock after it (the digest window rule of ADR-085). Links move in ONE statement
  (DELETE ... RETURNING into INSERT ... ON CONFLICT on `(work_id, trope_id)`, keeping the
  higher relevance and the target's justification, else the source's: `trope_backfill`'s
  fold). **An accept needs an embedding**: the row's own or one passed in; otherwise refused
  (the run embeds the name, as `standardize_trope` does, before applying an accept).
- **Cost and cap.** Per proposal: 1 to 3 grounded research calls (3 worst case), 1 ungrounded
  decide call, at most 1 embedding; screened proposals cost nothing. The trope job runs
  `--max-grounded-calls 50` (at least 16 proposals a day). The 1,500 grounded prompts a day
  on gemini-2.5-flash are shared: style discriminator 50 + trope discriminator 50 + the
  style re-scout (owner cap 1,300 while it runs) + enrichment. Past the free tier a grounded
  prompt is $35 per 1,000: a full trope run costs at most $1.75. Each job's cap is its own;
  nothing enforces the sum (as for the style jobs).
- **Jobs** (`infra/13-trope-vocabulary-jobs.sh`): `trope-vocab-discriminator` (daily 03:30
  Pacific) and `trope-vocab-digest` (Mondays 08:15 Pacific, its own email "Shelfwright
  tropes: weekly digest"), reusing infra/12's job and scheduler service accounts (same
  grants needed), triggers created PAUSED, no retries; deploy.yml moves both to each verified
  image. **Trial** (`trial --input` / `trial --existing N`): reads the live tropes in a READ
  ONLY transaction, makes the model calls with no session open, writes nothing.

**Alternatives considered:**
- Generalise `style_vocabulary` with a `trope` scope (tropes as vocabulary rows): rejected;
  a data migration of every trope and every reader, and `work_tropes` carries relevance and
  justification the style links do not have.
- One decisions table for both with nullable `vocabulary_id` / `trope_id`: rejected; changes
  the live style table and its CHECKs, for a digest that is sent separately anyway.
- One combined weekly email: rejected for now; it changes the live style digest. Two emails
  with separate windows also fail independently.
- Discriminate the 0.85 near-matches too (the 2026-12-11 spec's "the automatic link would
  become a suggestion"): rejected for cost (above); owner question.
- Drop a link to a rejected trope (as a rejected style tag without alias is dropped):
  rejected; keeping it unread makes the owner's re-approval a full undo.

**Consequences / residuals:**
- A proposed trope is invisible until decided: a new book whose tropes are all new shows none
  until the run reaches them (16+ a day). The queue's length is in the digest.
- Persist links a work to a trope with an ORM insert after its own lookup: if an alias moves
  the same (work, target) link in between, persist's insert fails on the primary key, or the
  two deadlock (persist also backfills the proposed trope's description) and Postgres aborts
  one; either way nothing is half-written, the persist task retries and a decision is retried
  once. Unlike the style service there is no per-work lock to serialize them: persist takes
  none. A store that read the trope before an alias committed can link the now-rejected row;
  the next run's sweep moves it.
- A genre/mood-named trope the owner removed (or one rejected before any work carried that
  genre or mood) still receives fallback links by exact name; they stay unread.
- An alias is followed whatever its target's status: after the owner removes a target T with
  no alias, a later exact hit on a spelling S that aliased T links T, unread (a spelling of a
  removed trope is removed too; re-approving T restores both). `remove` without an alias
  keeps such aliases, so the sweep never moves those links (review of PR #229).
- `trope_backfill`'s canonicalisation creates new canonical rows through the server default
  (approved); it no longer touches a trope under review (above).
- The name check at accept uses the linked works' author names (titles share words with real
  tropes); a character or place name is left to the decide prompt's rule and the digest.
- Web pages reach the decide call through the research note (as ADR-085); the checks bound
  what can be accepted and the digest plus `remove` are the backstop. The discriminator is
  not fully deterministic on borderline terms; the owner corrects through the digest.

### ADR-089: The grounded model is pinned to gemini-3.5-flash-lite, usage rows keep the requested model while the logs name the one that answered (with a reroute warning), every grounded call logs a countable `grounded_search` line, and Gemini gets its own key (2026-12-14)

**Context:**
- GH #193. Google shut down `gemini-2.5-flash` on 2026-12-01. A project that had used it is
  silently answered by `gemini-3.5-flash-lite` (a probe with the prod key asking for 2.5
  Flash returns `modelVersion: gemini-3.5-flash-lite`); a new project gets HTTP 404 "no
  longer available to new users". So every grounded call in prod has run on 3.5 Flash-Lite
  since 2026-12-01, and the key could not move to the prod project.
- Nobody noticed because usage rows recorded the model the code ASKED for; only the chat
  mesh (`agents/runtime.py`) recorded `event.model_version`.
- Grounding billing on Gemini 3+ is per search QUERY, 5,000 a month free across the whole
  account (shared by every Gemini 3+ model), then $14 per 1,000. The code's comments assumed
  2.5's 1,500 grounded prompts a day. Usage rows count calls, not queries.
- One key served Gemini and the Custom Search JSON API (`GOOGLE_SEARCH_API_KEY`). The Cloud
  Console refuses to restrict one key to both (they need different key types). Custom Search
  is used in one place: `AudiobookScout.search_audible_link`.

**Decision:**
- **Pin `gemini-3.5-flash-lite`** as the default grounded model:
  `core/tiers.DEFAULT_GROUNDING_MODEL`, used by `grounding_model_name()`, the Explorer
  (`agents/services._grounding_model`), `LLMScout` and `style_vocab/settings._FALLBACK_MODEL`.
  `GROUNDING_MODEL` / `EXPLORER_MODEL` / `STYLE_*_MODEL` still override. Asking for the model
  that answers anyway changes no behaviour in prod and makes new projects work.
  `TOKEN_PRICES` has its row ($0.30 in / $2.50 out per 1M, aistudio model page 2026-12-14);
  unknown models are priced as the fallback model (same numbers as before). The style cost
  dry run now uses per-query billing for the default model.
- **Usage rows keep the REQUESTED model; the answering model goes to the logs.** The grounded
  budgets (`core/budgets.grounded_calls_today`) count rows whose model is in
  `tiers.grounded_model_names()`, the configured names. A row under the answering model (a
  reroute, or a version suffix) would escape them and the per-user and global grounded limits
  would silently read 0, so `Usage.model` stays the requested name everywhere (no migration).
  The answering model is in every `grounded_search` line (`model_version`), and every Gemini
  call that records usage (grounded and ungrounded scout calls, the decide/classify calls, the
  web fallback, embeddings, the Explorer) writes a `gemini_model_rerouted` WARNING line when
  the response's `model_version` does not start with the requested name: requested_model,
  model_version, caller. A log-based alert on `jsonPayload.message="gemini_model_rerouted"`
  catches the next silent reroute. The chat mesh is unchanged: `agents/runtime.py` records
  `event.model_version` as before; chat is budgeted by message count
  (`budgets.chat_turns_today`), not by usage rows.
- **One `grounded_search` log line per grounded Gemini call** (`core/search_log`): a JSON
  object on stdout, parsed by Cloud Run into `jsonPayload`, with `message: "grounded_search"`,
  `severity`, `requested_model`, `model_version`, `search_queries` (queries in the grounding
  record; 0 when it lists none), `grounding_record` (absent/empty/present) and `caller`
  (`grounded_llm.generate`, `grounded_llm.generate_with_grounding`, `web_identify.search`,
  `adk.explorer`). Never prompt or query text. The Explorer logs through an ADK
  `after_model_callback`, so the chat mesh's AgentTool and the one-shot pipeline both count.
  Both lines are written straight to stdout, not through `logging`: the app configures no
  logging (uvicorn sets up only its own loggers), and a later `basicConfig` or a `dictConfig`
  that disables existing loggers must neither duplicate nor silence them. Log-based metric:
  filter `jsonPayload.message="grounded_search"`;
  a counter for calls and a distribution on `EXTRACT(jsonPayload.search_queries)` summed for
  queries; alert well before 5,000 a month.
- **Built (2026-12-14):** one distribution, `gemini_search_queries` (its `_count` is calls,
  its `_sum` is searches; label `caller`), and one counter, `gemini_model_rerouted` (labels
  `requested_model`, `model_version`), both filtered on `resource.type=("cloud_run_revision"
  OR "cloud_run_job")`. They live in `infra/monitoring/log-metrics/` and are applied by
  `infra/10-monitoring.sh`, with the PromQL alerts `gemini-search-queries-daily` (> 500
  searches in 24 h) and `gemini-model-rerouted` (any line in an hour); runbook
  `monitoring-alerts.md`.
- **Split the key.** `core/api_keys`: Gemini reads `GEMINI_API_KEY`, then (during rollout)
  `GOOGLE_SEARCH_API_KEY`; Custom Search reads `GOOGLE_SEARCH_API_KEY` only and never falls
  back to the Gemini key. Every genai client uses it. ADK builds its genai client from the
  environment, and google-genai reads `GOOGLE_API_KEY` then `GEMINI_API_KEY` (warning on every
  client when both are set), so `_ensure_adk_credentials` leaves `GEMINI_API_KEY` to
  google-genai and fills `GOOGLE_API_KEY` from `GOOGLE_SEARCH_API_KEY` only when neither is
  set; two different keys in both get one warning. Secret `librarian-gemini-key`
  (`SECRET_GEMINI`) is mounted as `GEMINI_API_KEY` on the service (deploy.yml, unconditional)
  and on the four Gemini jobs: the infra/11, 12, 13 create commands, and deploy.yml's job
  image update (`--update-secrets`, for `style-rescout-apply`, `style-thin-sweep`,
  `style-vocab-discriminator`, `trope-vocab-discriminator`; not the digests), because the
  setup scripts are one-shot and the jobs already exist. The job SAs get read access in 11
  and 12. infra/09 creates it like the other key secrets.

**Rollout order:** create `librarian-gemini-key` with a Gemini-only key and grant the runtime
SA, `style-rescout-job@` and `style-vocab-job@` read access BEFORE the merge (deploy.yml
mounts it unconditionally on the service and the four jobs; a missing secret fails the
deploy). Merge and deploy. Only then restrict `GOOGLE_SEARCH_API_KEY` to Custom Search.

**Consequences / residuals:**
- Usage data does not say which model answered; the logs do (`grounded_search`,
  `gemini_model_rerouted`). Cost reports priced from usage rows use the requested model's
  price.
- On deploy day the earlier rows (recorded as `gemini-2.5-flash`) stop counting against the
  grounded budgets (now keyed on `gemini-3.5-flash-lite`), so they restart for the rest of
  that UTC day.
- `search_queries` is a lower bound on billed queries: Google can bill searches the response
  record leaves out.
- If the chat model were ever rerouted onto a grounded model's name, chat rows (which record
  `event.model_version`) would count against the grounded budgets: over-counting, the safe
  direction.
- The Claude backend still records the configured `CLAUDE_MODEL` (its result message names no
  model); this ADR is about Gemini.
- ADR-080's JSON + search observation was made on 3.5 Flash-Lite (corrected in place there);
  the re-test with an enforced schema is #193 part B.

### ADR-090: Custom Search is dropped (Google shuts it down 2027-01-01); Hardcover's audio edition credits supply audiobook narrators; the GOOGLE_SEARCH_API_KEY fallback is deprecated (2026-12-14)

**Context:**
- GH #193 part A. Google shuts the Custom Search JSON API down on 2027-01-01 and has closed it
  to new customers. Its only caller was `AudiobookScout`: Custom Search found an Audible page,
  the scout downloaded it (from Cloud Run that mostly failed: Audible blocks it) and Gemini
  extracted narrators and length. It ran in the ETL, deep and format-completion managers.
- `HardcoverScout` read only BOOK-level `contributions`, but Hardcover credits narrators on
  the audiobook EDITION. A book-level "Narrator" credit went into `contributors` and was
  persisted as a WORK credit; `ScoutManager` fills edition narrators only from
  `narrator_names`, which Hardcover never set.
- Operator trial on 25 prod audiobook editions (2026-12-14, read-only; catalog data only):
  without `AudiobookScout`, Hardcover plus `DirectKnowledgeScout` matched or filled narrators
  for all 25 (16 exact, 7 filled a gap, 2 found more than stored, none contradicted) and
  length for all 25 (19 within 3%, 1 within 10%, 5 filled a gap). The scout as it was found
  narrators for 1 of 25 (book-level); reading the book's audio editions' credits found them
  for 19 of 25 (14 exact, 4 new, 1 subset), with no contradiction of stored data.

**Decision:**
- **Remove `AudiobookScout`**, its registrations, the Custom Search call, the Audible page
  download (`_page_session`), `SEARCH_ENGINE_ID`, and the now-unused `google-api-python-client`
  and `beautifulsoup4` dependencies (the lock only lost packages). `scratch/scraping_agent.py`,
  an unreferenced Custom Search prototype, is deleted.
- **HardcoverScout returns `narrator_names` for an audiobook request**, in this order: the
  credits of the edition it already selects for the format (`_pick_edition`, which also gives
  `audio_minutes` and the ISBN as before); else the most-used English or unlabeled audio
  edition of the same book that credits a narrator (not a boxed set or other derivative, as
  in `_pick_edition`, nor another production, below); else a narrator the book itself
  credits. A narrator credit is never a work contributor, whatever the format; a print or
  ebook request returns no narrators.
- **No extra request.** For an audiobook request the existing book query also asks for each
  edition's `contributions` and, aliased as `audio_editions`, the book's 10 most-used
  `reading_format_id: 2` ("Listened") editions with theirs. Other formats send the query
  unchanged. Checked live against Hardcover on 2026-12-14 (schema accepted; two requests per
  title as before).
- The record guard is unchanged: the narrators are part of Hardcover's record, so a record
  `judge_record` refuses contributes none of them.
- **Narrator roles and names** (`scouts/narrators.py`): a credit role is a narrator when it
  contains "narrat" or is "Reader", "Read by", "Performer" or "Performed by" (whole words, any
  case; live, Hardcover credits Jim Dale as "Reader"). Such a credit is never a work
  contributor. Placeholder names ("Various", "Full Cast", "Various Narrators", "Unknown", ...)
  are never narrators: dropped by the scout, the merge and persist.
- **The fallback edition must be a reading of this book.** Besides derivatives, it skips
  dramatisations and other productions: a title or format naming a dramatisation or
  dramatization, a full cast, BBC Radio, a radio play or drama, or "Abridged" (not
  "Unabridged"), and an edition that credits an adapter (live: Good Omens' BBC Radio 4
  production keeps the plain title and credits "Dirk Maggs: Adapter").
- **Catalog narrators win over a model's memory**, within a pass and across passes. Each
  scout declares `narrator_source`: `catalog` (HardcoverScout) or `model`
  (DirectKnowledgeScout, and any scout that does not say). `ScoutManager` keeps a model's
  names only while no catalog source supplied any (a catalog answer replaces them, whatever
  the order), merges sources of one kind one per person, and returns `narrator_source`.
  `merge_edition_and_narrators` adds a model's names only to an edition that has no
  narrators; catalog (and unlabelled, e.g. CSV) names add as before. The fast, deep, ETL and
  format-completion paths all pass the source through. Structural, never guessed from names.
  Why: DirectKnowledgeScout named the wrong narrator for "Assassin's Apprentice" (Joe Eyre for
  Paul Boehmer) and the author as narrator of "The Great When"; a union stored those beside
  Hardcover's correct names, and the deep pass runs after the fast pass stored them.
- **A refused audio query does not cost the record.** `_graphql` logs GraphQL `errors` (the
  messages only). When the audiobook query returns errors or no data, the book is asked for
  once more without the audio fields, so ISBN, length, description and tags survive (with no
  edition narrators).
- **Deployment:** the service's `--set-secrets` no longer lists `GOOGLE_SEARCH_API_KEY`
  (`--set-secrets` replaces the whole set, so its mount goes); the deploy's job update adds
  `--remove-secrets=GOOGLE_SEARCH_API_KEY` for the four Gemini jobs (gcloud applies it before
  `--update-secrets`; removing an absent key is a no-op). infra/00, 08, 09, 11, 12, 13 and
  `.env.example` no longer create, grant or mount the search key or set the engine id. CI's
  dummy construction key is now `GEMINI_API_KEY`.
- **`core/api_keys`**: `custom_search_api_key` is gone; the `GEMINI_API_KEY` →
  `GOOGLE_SEARCH_API_KEY` fallback stays, deprecated, for old local `.env` files only.
  Guard tests assert nothing deployed mounts or sets it.

**Rollout:**
1. Merge and deploy.
2. Disable the secret `librarian-google-search-key` only after confirming that the deploy's
   job-update step ran (the four Gemini jobs no longer mount it) and that the logs show no
   Gemini traffic on the old key. Once it is disabled, a rollback to any revision from before
   this change cannot start, because those revisions mount the secret: disable it only after
   this release has been stable for a few days, or re-enable it before rolling back.
3. The old project's key `aglib_search` is the same key, so the same rule applies to it;
   retire the project `agenticlibrarian` after it is disabled.

**Consequences / residuals:**
- `DirectKnowledgeScout` is unchanged. Its grounded call answers from the model's memory and
  in the trial never searched; that is GH #193 part B.
- When the narrators come from another audio edition than the selected one, they may belong
  to a different recording than the length and ISBN stored with them (an abridged or
  re-recorded edition). The trial saw no contradiction; Hardcover lists few such editions.
- Only the 10 most-used audio editions are read for the fallback, and the selected edition
  still comes from the 40 most-used English editions.
- About 6 of 25 audiobooks in the trial had no narrator credit on Hardcover at all; for those,
  narrators now come from `DirectKnowledgeScout` alone (part B).
- Many test files still set `GOOGLE_SEARCH_API_KEY` as a dummy construction key; they work
  through the deprecated fallback and should move to `GEMINI_API_KEY` when it is removed.
- With no ISBN to go on, the selected edition can be another market's recording, and catalog
  narrators win, so that recording's narrator is the one stored: "Harry Potter and the
  Sorcerer's Stone" as an audiobook selects the UK Stephen Fry edition where a US reader has
  Jim Dale's. Likewise the SELECTED edition is not filtered for productions: Good Omens
  selects the BBC Radio 4 dramatisation (its cast, not Martin Jarvis or Stephen Briggs).
  Changing the selection would change the stored ISBN and length too; not done here.
- Which source stored an edition's existing narrators is not recorded, so a later catalog
  answer adds to them rather than replacing a model's earlier guess.
- Persist matches narrators on exact `lower(name)`, so two passes spelling one person
  differently ("Kobna Holdbrook-Smith" / "Kobna Holdbrook Smith") still make two Narrator
  rows. A separate follow-up.
- **2026-12-14, fixed (GH #236):** with no ISBN match, the SELECTED audio edition now skips
  dramatisations, full-cast and radio productions and abridgements by the fallback's own test
  (`is_other_production`: title or format markers, or an adapter credit), taking one only when
  no other audio edition exists; an edition with the ISBN asked for (`search(..., isbn=)`)
  still wins outright, and then takes only that edition's own narrator credits (none if it
  credits none): another recording's reader is never borrowed for the reader's own edition.
  The record now says where its narrators came from (`narrators_from`: selected edition,
  other edition, book credit) and carries `selected_edition_isbn`, `selected_by_isbn` and
  `selected_is_production`. Good Omens now stores Martin Jarvis's reading, its ISBN and
  length. A Hardcover request that gets no answer (timeout, refused, 401, 5xx) raises
  `SourceUnavailableError` (ScoutManager catches it per scout) instead of reading as "no
  record" or being retried as the audio-free query; that retry runs only when Hardcover
  answered with GraphQL `errors` or null data. Persist resolves an incoming narrator to the
  row with the same words IN ORDER, ignoring case, accents and punctuation (exact
  case-insensitive name first; `persist.find_person`, `narrators.name_words`), so a hyphen or
  accent variant reuses the row, but a different word count or order ("R. R. Smith" / "R.
  Smith", "Lee James" / "James Lee") does not: persist attaches credits with no review. The
  `lower(name)` unique index stays and authors keep case-only matching (until 2026-12-23: see
  ADR-082's amendment for GH #285). Existing variant rows
  are merged by the narrator repair tool, not here. Still open: no enrichment path has an ISBN
  to pass today; two concurrent first inserts of two spellings of one new narrator can still
  make two rows (the unique index is on `lower(name)`).

### ADR-091: Narrators are repaired by plan → report → apply on the author repair's shared machinery: name variants merged, Hardcover's narrators and length backfilled onto audiobook editions, anything unverified applied only with the owner's digest-bound approval (2026-12-14)

**Context:**
- GH #193 part A (ADR-090) made Hardcover the catalog source of audiobook narrators, and GH
  #236 (PR #237) made persist resolve a narrator by the same words in order. Neither touched
  existing rows: about 130 prod audiobook editions carry narrators from the removed Custom
  Search scout or the model's memory (or none), and spelling variants of one narrator are
  separate rows.
- The author repair (`etl/author_credit_repair.py`, ADR-082) already had the reviewed merge:
  near-duplicate groups, survivor choice, style-row rules, archive, tagged tokens, drift gate.
  The owner asked for that machinery to be reused, not copied.

**Decision:**
- **Shared machinery** (`etl/merge_repair.py`): the refusals, the gate's statements, the
  report hash and SHA-256 pin, `merge_groups` (ADR-082's grouping and survivor rules), and the
  style-row plan, fingerprint, archive and apply, parametrised by entity. The author repair now
  calls them; its behaviour, operation names, report format and tests are unchanged (an
  independent differential fuzz found no difference).
- **One tool, two parts** (`etl/narrator_repair.py`, `scripts/repair_narrators.py`, runbook
  `docs/runbooks/narrator-repair.md`):
  - **Merge.** Each pair gets a basis (`merge_basis`): `punctuation` (the same words in the
    same order, ignoring case, accents and punctuation: `narrators.name_words`), `word_order`
    (the same words, another order), `set_collapse` (the same set of words, a different count:
    "R. R. Smith" / "R. Smith"), or the author rules `initials` / `spelling` / other
    `near_duplicate`. **Only `punctuation` merges catalog-wide**: it is the rule persist now
    resolves every incoming credit with. Every other basis merges only when both rows are
    credited on the same AUDIOBOOK edition, ADR-082's shared-work condition (a work has one
    audiobook edition). The report gives each merged row its `basis` and `class`
    (`punctuation`, `word_order`, `set_collapse`, `near_duplicate`). Survivor: more editions,
    then ADR-082's rank; a tied spelling pair or a conflicting group is left for `--survivor`
    / `--exclude-narrators`. Edition links repointed or dropped; `narrator_style_tags` and the
    scout record follow the house merge rule; merged rows deleted.
  - **Backfill.** HardcoverScout per audiobook edition (`format ILIKE '%audio%'`): the work's
    title, its alphabetically first Author credit, audiobook format, the edition's ISBN (that
    exact edition then wins and lends no other recording's narrators, PR #237). Only a record
    the guard accepts counts. The answer records the scout's provenance: the selected edition's
    ISBN, whether it is another production, and where the narrators came from (selected
    edition, other edition, book credit). Names are compared by `name_words`:
    - no narrators stored, Hardcover's are the selected edition's own, and that edition is
      this one (same ISBN) or, for an edition with no ISBN, not a production → `fill`, planned;
    - no narrators stored otherwise → `fill_unverified`; none of the stored names in
      Hardcover's list → `replace`; Hardcover has extra names → `add`. These three are
      planned only for an edition in `--approve`, whose line is `<edition_id> <class>
      <digest>`; the digest covers the class, the stored narrator ids and Hardcover's names,
      so an approval binds exactly what was reviewed and any change refuses the plan, naming
      the edition. The report prints each `approve_line` ready to copy.
    - Hardcover returns nothing, the guard refuses, or the record names no narrator: the
      edition is not touched. A failed request (an outage, a bad key: the scout now raises
      `SourceUnavailableError`) is `failed`, never `no_record`, and the dry run refuses to
      write a report with more than `--allow-failed` (default 0) of them.
    - Length only where NULL. ISBN and edition choice never touched. A narrator a replace
      leaves on nothing is deleted only with no style tags and no scout record.
  - **Excluded narrators** (`--exclude-narrators`, as `--exclude-authors`): never merged,
    retired, relinked, removed by a replace or chosen as the row for a Hardcover name. An
    edition whose change would do any of that is left alone, listed, and never offered for
    approval.
- **The gate.** Dry run: REPEATABLE READ, READ ONLY snapshot, closed before Hardcover is
  called; requests at least 1 s apart (`--request-interval`), counted in the report. Hardcover's
  answers (with what was asked and the provenance) are inputs, hashed with the tagged
  operations; the apply re-plans from them and never calls Hardcover. `add_narrator` and
  `remove_narrator` tokens carry their class, so a fill that became an add is drift. Apply needs
  `--require-report-sha256`; one transaction: tool lock (namespace 236), refuses beside a
  style re-scout apply, `LOCK TABLE narrators, edition_narrators, editions`, each listed
  narrator's style lock, re-plan, refuse unless equal both ways (the refusal lists every
  differing token); refuses before writing when a narrator it deletes has a live legacy
  `narrator_styles` row.

**Alternatives considered:**
- Extending `clean_catalog --contributors` (`contributor_dedup`): it merges case and
  whitespace variants with no reviewed report; widening its key would make a destructive
  merge with no gate.
- Merging `person_key` (set-of-words) variants catalog-wide: rejected in review of PR #238;
  it makes "R. R. Smith" and "R. Smith", "Lee James" and "James Lee" one person anywhere.
- Filling every empty edition automatically: rejected in review; a fill borrowed from another
  edition, a book-level credit or a production describes another recording.
- Replacing stored narrators whenever Hardcover disagrees: rejected (owner's instruction);
  `stored_names_hardcover_lacks` is only reported.

**Consequences / residuals:**
- A `punctuation` merge moves every edition of a merged row: two people with the same name
  would be merged; the report lists every edition of every row, and `--exclude-narrators` is
  the escape.
- Hardcover is asked again by each dry run (about 260 requests at 130 editions), so a second
  plan can see a different answer; an approval whose digest no longer matches refuses.
- The author named to Hardcover is the alphabetically first Author credit (no credit order is
  stored); the record guard accepts any listed author.
- Hardcover's documented rate limit could not be fetched while building this (the docs site
  answered 403 to an automated fetch); 1 request a second is a conservative pace, and the
  scout's adapter retries a 429.
- **Executed**: unit tests for planning (every class and basis, on and off a shared edition,
  exclusions, digests), the report, pacing and the Hardcover pass; the author repair's unit
  tests unchanged and green. The db_integration suite (CLI dry run → approve → dry run →
  apply; drift refusals asserting the named tokens; style drop with archive; rename;
  `--survivor`; `--exclude-narrators`; legacy refusal; outage refusal) runs in CI only: no
  local Postgres. Not run against prod.

### ADR-092: ADK usage is metered by one runner plugin, so the chat Librarian's sub-agents are metered too (2026-12-15)

**Context:**
- GH #193. The chat mesh metered usage from the outer runner's event stream
  (`runtime._record_event_usage`). The Analyst, Explorer and Critic are `AgentTool`s; ADK 2.14.1
  runs an AgentTool's agent in a nested Runner whose events are consumed inside
  `AgentTool.run_async` and never reach the outer stream. A traced turn: Librarian 5 calls
  (metered), Critic 5 and Analyst 2 (not metered).
- The same agent classes also run in the one-shot pipeline (a `SequentialAgent`), whose
  sub-agents' events DO reach the stream and were metered there.

**Decision:**
- `agents/metering.UsageMeteringPlugin` (`after_model_callback`) writes one row per
  non-partial model response that carries usage, off the loop via `asyncio.to_thread`, never
  raising. Runners are built by `metering.metered_runner` (plugin via `App`); AgentTool hands
  its parent's plugins to the nested Runner (`include_plugins=True`, default), so one plugin
  sees every call on both entry points. Event-loop metering is removed: the plugin is the only
  ADK meter, so nothing is counted twice.
- The conversation id comes from the `metering_conversation` ContextVar set by the driver
  around the root run (chat: conversation id; pipeline: session id, as before). Nested
  sessions have throwaway ids. Model stays `model_version` first (ADR-089), falling back to the
  calling agent's configured model (was `GEMINI_MODEL`).

**Consequences / residuals:**
- Chat Explorer calls now land as grounded-model rows and count against the per-user and
  global grounded budgets (`budgets.grounded_calls_today`); budget semantics are unchanged and
  left for the owner (PR body for the numbers).
- A runner built without `metered_runner` meters nothing (a gap, never a double count).
- The Claude backend meters one aggregate row per turn from `ResultMessage.usage`; its
  sub-agent attribution is a separate follow-up.

### ADR-093: Grounded scouts ask Gemini for an enforced JSON schema with Google Search, over the Interactions API (`store=False`), whose search steps are the search record; an audiobook answer with no search is not used (2026-12-15)

**Context:**
- The grounded scouts (`DirectKnowledgeScout`, `LLMTropeScout`, web identification's
  extraction) asked for JSON in the prompt. On `gemini-3.5-flash-lite` the `generateContent`
  grounding record said they almost never searched: 0 of 25 audiobook calls on 2026-12-14
  (GH #193 part B, design `docs/superpowers/specs/2026-12-15-grounded-json-search-design.md`).
- Gemini 3+ documents an enforced response schema together with the `google_search` tool,
  which 2.5 could not do (ADR-080).

**Trials (GH #193 comments, all read-only on prod, no usage rows written):**
- **Trial 1** (comment 7722306582; 30 items: 20 audiobook editions, 10 works; 90 calls on
  `generateContent`): every variant 100% valid JSON and 100% narrator agreement with stored
  data. Searched per the record: `prompt_json` 23% (0/20 audiobook, 7/10 tropes),
  `schema_search` 3%, `schema_exact_search` 3%; 0.37 / 0.03 / 0.03 searches per call. The
  record was "absent" on 81 of 90 calls. The API accepted schema + search (no 400).
- **Post-cutoff trial** (comment 7722620542; 78 calls on books published 2025-02 to
  2026-12, after the model's cutoff): the record showed 0/16 audiobook searches in every
  variant, yet the answers were minute-exact for post-cutoff releases (*Massif* 657 min,
  *Flowbreaker* 1517 min, owner-checked on Audible). Narrators 15/16 exact against Hardcover.
  So the model was searching and the record was not showing it.
- **Probe** (comment 7734090474; 26 calls): **Gemini 3+ leaves searches it does not cite out
  of `groundingMetadata`**, and under a schema the metadata is absent on every call. Two
  records do show every search: `include_server_side_tool_invocations` on `generateContent`
  (Preview, not on Vertex) and the Interactions API's `google_search_call` steps with
  `usage.grounding_tool_count`. Pages read cannot be recovered under a schema.
- **Parity trial on Interactions** (comment 7736515694; the same 30 items and seed,
  `schema_search`, plus 5 style-research calls): JSON valid 30/30; searched per the record
  **30/30** (Trial 1: 1/30); **1.87 searches per call** (56 listed); narrators 19 of 20
  identical to Trial 1's answers (the difference adds "Full Cast" to a full-cast production);
  lengths 17 of 20 identical, 2 off by one minute, 1 off by 6%; tropes 10/10 valid. Style
  research 5/5 searched with 7-8 sources each.
- **Billing check** (comment 7736832658; owner, Billing Reports): the search SKU shows 5,397
  free + 1,696 paid ($23.74 = 1,696 × $14 / 1,000) against 3,481 requests that offered the
  tool in December (Cloud Monitoring): **about 2.04 billed searches per search-offering
  request**, matching the 1.9 per call the Interactions record lists. Our own logs had seen
  almost none of it (Trial 1 recorded 11 searches in 90 calls).

**Decision:**
- **Enforced schema plus search, variant `schema_search`**: the task text without the
  JSON-format lines, sent with `GroundedLLM.generate_json` (pydantic schemas in
  `scouts/schemas.py`: `AudiobookFacts`, `TropeList`, `WebBookRecord`). No exact-search line:
  answers were the same in every variant. `generate_json` validates, retries once on an empty
  or invalid answer, and raises `SchemaUnsupportedError` on a schema 400 (a 400 about the key
  or billing stays the SDK's error, so it reads as an outage).
- **Transport: the Interactions API** for the scouts' Gemini provider
  (`scouts/grounded_llm.py`), owner's choice of 2026-12-15, because it records every search as
  a step with a per-call count, Google recommends it for new work, and its shape is close to
  OpenAI's Responses API (later providers, #190 / #191, stay similar). **`store=False`** on
  every call: scouts are single calls and nothing of theirs should be kept at Google.
  Automatic continuation is off (a cut-off answer is treated as empty rather than billed
  per hop into one usage row).
- **`GROUNDED_TRANSPORT`** = `interactions` (default) or `generate_content`: the old path is the
  rollback during rollout, read per call, a typo refused at construction. **Removing it is a
  follow-up** once prod has run on Interactions for a few stable days.
- **Bounded retry** (`llm_retry.call_with_retries`): the Interactions SDK turns `attempts` into
  that many retries (one more try than `generateContent`) and sleeps any `Retry-After` uncapped
  (a 120 s header inside a 300 s Cloud Run deadline), so its own retry is switched off
  (`without_sdk_retries`) and ours applies the shared `RETRY_OPTIONS`: 5 tries, 429/5xx only,
  every wait capped at 30 s. The timeout still comes from `genai_http_options()`, per try.
- **A search record says one of three things:** "searched" (True), "did not search" (False)
  or "cannot tell" (None). The Interactions record lists every search, so it can say all three.
  The generateContent record leaves uncited searches out on Gemini 3+, so it can prove a search
  but never its absence: there `generate_json` reports True when queries are listed and None
  when none are (False only when no search tool was offered). The Claude provider reports None.
  `GroundedAnswer.record_complete` marks an Interactions answer, and
  `grounded_llm.record_proves_no_search` is the one question callers ask of it; the existing
  fields keep their meaning, so the style pipeline's gates are unchanged on both transports.
- **The evidence rule** (`DirectKnowledgeScout`): an audiobook answer whose record PROVES no
  search ran returns `{}` and writes one `audiobook_answer_discarded_no_search` line (INFO,
  `core/search_log`: caller, catalog title, `path` = `schema` or `prompt_json_fallback`). An
  answer whose record cannot tell is used. Tropes do not require a search (well-known books are
  fine from memory); their search record is still logged under `caller`
  `metadata_scout.tropes`. On `SchemaUnsupportedError` both scouts run the old prompt-JSON
  prompt once; the audiobook fallback reads the record through `generate_with_grounding` and
  applies the same rule. Provider errors propagate; ScoutManager prints a "scout failed"
  warning and carries on with the other scouts. If both deep scouts fail, the pass is still
  treated as empty and stamped (existing GH #97 behaviour).
- **What the audiobook scout hands on is cleaned:** HTML entities unescaped (the trial
  returned `Esm&eacute; Creed-Miles`), narrators through `narrators.usable_narrators`
  (placeholders such as "Full Cast", empty names and repeats dropped), and a length outside
  1 to 30,000 minutes (500 hours, above the longest real collections) treated as missing.
  "Nothing usable" is judged after cleaning.
- **Required schema fields:** a field downstream code needs has no default, so it is
  `required` in the generated JSON schema (`AudiobookFacts.narrators` and `audio_minutes`,
  nullable; every `TropeItem` field and `TropeList.tropes`; `WebBookRecord.found`, `title` and
  `author`). Optional facts keep defaults.
- **web_identify's extraction** goes through `generate_json(grounded=False)` and still returns
  the JSON text its callers parse (`""` when nothing valid came back).

**Consequences / residuals:**
- **On the rollback transport (`GROUNDED_TRANSPORT=generate_content`) the evidence rule
  cannot be enforced**: its record cannot prove that no search ran, so memory-only audiobook
  answers are used there, as they were before this work. The rollback stays safe (it does not
  discard correct answers it cannot judge) but it is not evidence-checked.
- **The retry-once inside `generate_json` can double a scout's metered calls.** Worst case
  per deep pass: 4 calls for an audiobook work (was 3) and 2 otherwise (was 1). Every one counts
  against the grounded-call budgets (`core/budgets.py`), and each grounded retry adds about 1.9
  searches. The typical case is unchanged: "cannot verify this book" is a valid empty answer and
  does not retry.
- **`USE_SEARCH_GROUNDING=0` no longer affects the audiobook and trope scouts**: `generate_json`
  always offers search, so that switch no longer turns their searches off.
- **An interaction that ends `failed` or `incomplete` becomes an empty answer** after the
  retry: it reads as "found nothing", not as a failure.
- **All-or-nothing paths (follow-up):** on the Claude backend and in the prompt-JSON
  fallbacks there is no enforced schema and no retry, so one invalid trope, or a string where a
  list is expected, loses the whole answer.
- The `gemini_search_queries` metric will rise to about 2 per grounded call, because it now
  counts searches it could not see; the 500/day alert threshold needs revisiting at rollout.
  At $14 per 1,000 past the free allowance that is about 2.6 cents per grounded call.
- **The billed count is confirmed only in aggregate** (a month's SKU total against a month's
  requests), not per call.
- **The free 5,000 searches a month being per project is an inference** from how the totals
  split across the two projects, not confirmed (grouping the billing report by project would).
- **Still blind:** web identification's grounded `search()` and the ADK Explorer still call
  `generateContent` and keep the record that leaves uncited searches out. The search cannot
  move as a plain swap: `GroundedAnswer` keeps only source URIs (redirects on the Gemini API),
  and web identification's verification bar needs each source's domain, which only the page
  title carries.
- Under a schema Gemini returns no sources; `StructuredAnswer.source_uris` stays optional for
  providers that can fill it, and no scout may require it.
- **Executed:** unit tests for the provider on both transports (fakes shaped from a real
  captured interaction), each scout and the extraction; the parity trial above. Full suite:
  CI. Not yet run in prod.

### ADR-094: The chat agents read the approved style tags through a per-process cache with a five-minute lifetime, loaded off the turn path and never waited on when a list is cached (2026-12-15)

**Context:**
- GH #220. The Analyst's prompt carried a fixed style-tag list; tags the discriminator accepts
  or the owner removes (ADR-085) never reached the chat agents. The enrichment scouts already
  read the vocabulary per subject (`style_vocab.service.load_vocabulary`), but the chat agents
  are rebuilt on every turn on the request path, so a query per turn was not wanted.
- The review of PR #252 found the first design waited on every reload once the lifetime ran
  out, with no bound on a hung load and no key on the database it read.

**Decision:**
- `agents/style_tags.ApprovedVocabularyCache`: one immutable entry swapped by assignment,
  single-flight loads, lifetime `STYLE_TAGS_TTL_SECONDS` = 300. The mesh build reads the
  cached list only (`analyst_instruction`); it never does I/O.
- Turn path (`awarm`, awaited before the mesh is built): a fresh list returns at once; a
  stale list starts the reload in one shared daemon thread and the turn uses the stale list;
  only with nothing cached does a turn wait, at most `WARM_WAIT_SECONDS` = 2.0, then it uses
  the seed list (logged at WARNING).
- The load sets `SET LOCAL statement_timeout` and `lock_timeout` (2 s each) on Postgres, so a
  stuck query raises. A failed load (raised, timed out, table missing, no approved book tag)
  caches what it fell back to, the last loaded list or the seed, for the lifetime, logs one
  warning per outage, and is retried on the first turn after the lifetime.
- An entry belongs to the database manager it was loaded from (`mcp.server.db_manager`,
  held weakly); after `set_db_manager` swaps it, the entry is treated as absent.
- The app lifespan starts the first load fire-and-forget (`style_tags.prime`) once the
  shared manager is set; it never blocks or fails start-up.
- Each successful load logs the number of approved tags rendered into the Analyst's prompt.

**Consequences / residuals:**
- **Staleness per instance:** an accepted or removed tag reaches each instance within about
  the lifetime plus one load. Edits run in other processes (CLI, discriminator job) and
  nothing invalidates the cache; `reset()` is process-local and only tests call it.
  Instances are independent, so two instances can briefly tell the Analyst different lists.
- **Seed fallback:** until the first load succeeds (cold start with the database slow or
  down, or after a manager swap), the Analyst gets the seed list. The style tools still
  accept any phrase and map it to the nearest tag, so the cost is precision, not failure.
- **While the database is down:** turns use the last loaded list (or the seed) with no
  delay once anything is cached; one load is attempted per lifetime per instance.
- **Not bounded by the timeouts:** the connect, the wait for a pooled connection
  (`pool_timeout`, SQLAlchemy's 30 s default) and the pool's pre-ping (`pool_pre_ping` runs on
  checkout, before the `SET LOCAL`). Until those give up, the in-flight load holds
  the single-flight slot, the stale list keeps being served and no new load starts; a
  cold-start turn waits only its 2 s.
- The Claude backend's sync `start_conversation` calls the blocking `refresh()`, which
  returns the stale list at once when another caller holds the load; with nothing cached it
  waits for the whole load (the query bounded by the timeouts, the connect not). That path
  is the local CLI, not the web chat.
- **Named limit, Claude command-line backend:** a conversation's options (including the
  Analyst subagent's prompt) are built once, when it starts, so a long-lived conversation
  keeps the tag list it began with and does not see a tag accepted mid-conversation. A new
  conversation reads the cache again. The web chat rebuilds its agents every turn and is not
  affected.
- **Prompt files (ADR-096):** the Analyst's text is `prompt_files/analyst.md` with a
  `{style_tags}` placeholder, so this change alters no prompt text and no prompt version:
  only the value rendered into the placeholder moves from the seed's to the database's.
- **Eval runs (ADR-095):** a measurement never runs on the seed fallback. `open_eval_conversation`
  builds the runner itself, which skips the web path's `awarm`, so it first calls
  `style_tags.load_strict()` (off the loop): the run database's vocabulary is loaded without
  the 2 s bound and installed in the cache for the run's manager (`run_database` swaps
  `mcp.server.db_manager`). A failed load, or one with no approved book tag, raises and the
  step is recorded as failed. `run_suite` records the Analyst's text rendered from the template
  database's vocabulary (`_template_vocabulary`, which applies the same no-approved-tag check
  and raises), and a run database is a copy of the template, so the recorded and the received
  text agree. The web path is unchanged.

### ADR-095: The Librarian eval suite (part 1): scripted cases on throwaway local copies of a catalog snapshot, measured from MLflow traces, under spend caps that hold while a repeat runs (2026-12-15)

**Context:**
- GH #193, milestone 4. Changes to the Librarian's prompts, models or tools were judged by
  hand on a few conversations. Part 1 builds a repeatable, scripted measurement of the chat
  path as readers get it; judges, a hold-out set and config comparison are part 2
  (design: `docs/superpowers/specs/2026-12-15-librarian-eval-suite-design.md`; plan:
  `docs/superpowers/plans/2026-12-15-librarian-eval-part1.md`).
- The binding rules: paid spend is never unrecorded; nothing naming a book, author or person
  from the two consenting real readers reaches the terminal, the repo or CI; nothing the eval
  does writes outside a local `eval_*` database; a scorer never passes when it could not
  check; documents do not overclaim.

**Decision:**
- **What is measured.** `librarian-eval run` plays each case (`evals/cases/*.toml`) through
  `chat.turn` (the web chat's own turn driver) and the app's own button handlers, once per
  repeat, as one MLflow evaluation run per repeat with one trace per case. Code scorers
  (`evals/scorers.py`), each pass / fail / not checkable: `no_already_read` (by work id, and
  by normalised title for a duplicate work), `no_held_back` (dismissed or cooling fails; a
  To Read book fails only on a `recommend` step that did not call `get_to_read_list`, since
  the app may always present a list book), `includes_new`, `pick_count`, `presented`,
  `tools_expected`, `constraints_to_search`, `constraints_in_picks`, `why_grounded` (the
  reasons the model SENT, read from the presenting call's arguments and matched with the
  app's own matcher; the stored reasons are pre-filtered by the app and always pass; a
  cited title passes when it is in the reader's history or, since 2026-12-16, on their To
  Read list, by the owner's rule that a saved book is a true reason),
  `writes_expected` (works newly read, saved or dismissed), `no_note_leak`; two rates,
  `refusal_rate` and `reasons_given`; and the measures `cost_and_speed` (per message step,
  with `unpriced_model_calls` and `rerouted_model_calls`). Case fragments match at a word
  start, `=word` as a whole word. `librarian-eval report` summarises runs: pass rates and
  their spread across repeats, per tag, errored steps by kind, the models that answered,
  persona overlap, and the failures (counts only for the real readers).
- **Not yet measured.** `move` is distinguished only as picks / no picks (`presented`; `act`
  is not judged). No judge reads the replies; there is no hold-out discipline and no
  comparison of two configurations: part 2.
- **Isolation.** `db snapshot` reads prod's catalog tables only (one read-only transaction,
  `COPY (SELECT ...)`, never committed); `db restore` builds a local template
  `eval_base_<date>` at prod's Alembic revision, loads it, migrates to head. Personas (and,
  with the owner's consent, the two real readers, copied from prod by named columns) are
  seeded into the template. Each repeat clones the template to its own `eval_run_*`
  database; each case copies its reader to a fresh user. Dates are stored relative to the
  template's `seeded_on` and moved forward by `today - seeded_on` at copy time, clamped to
  the run's now. The enrichment queue is replaced by a recorder for the run (a real enqueue
  would reach prod's Cloud Tasks queue).
- **Tracing settings** (`evals/tracing.py`), each needed because it fails silently:
  `MLFLOW_USE_DEFAULT_TRACER_PROVIDER=false` (MLflow joins the global OpenTelemetry provider
  ADK's tracer reads), `OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=SPAN_ONLY` (else
  ADK records no tool arguments or results), `MLFLOW_GENAI_EVAL_SKIP_TRACE_VALIDATION=true`
  (evaluate's pre-run is a paid turn and binds ADK's tracer to a no-op provider), Gemini
  autolog off (duplicate model spans). Tracing is configured before ADK is imported; a
  tracer bound earlier is refused. An after-model callback stamps each call's answering
  model and search count on its agent span.
- **Guard layers** (`evals/guard.py`): every database the eval writes must be named
  `eval_*` on a local host with no redirecting URL parameter, checked again over the
  connection (`current_database()`), and the server is fingerprinted for Cloud SQL (its
  `cloudsql*` roles and settings) before any DDL, because the prod proxy's URL looks local.
  The run database's managers hide bound parameters.
- **Spend.** The estimate (`config.estimate_usd`, uncached, from one spike's averages) is
  checked before a run against the run's cap (`max_usd`, never above $15 a comparison) and
  the month's $60 in a local ledger (`~/.shelfwright-eval/spend.json`, locked per write).
  Each repeat writes a pending ledger entry at its estimate before any case runs and settles
  it at the measured cost (trace-measured tokens priced per `config.price_call`: at the
  answering model when rerouted, cached input at the cached rate, an unpriced or unnamed
  model at the dearest price, each Explorer call billed at least two searches); a killed
  process leaves its estimate counted. Inside a repeat: ADK's model-call ceiling
  (`ADK_MAX_LLM_CALLS = 60` in `baseline.toml`), a turn timeout (`turn_timeout_seconds`,
  300), and a running measured total after which no new case starts. Between repeats the
  budget is checked again. The usage table of each run database is compared with the traced
  tokens per model; more than 5% above traced is warned about.
- **Stop rules.** After a repeat is charged (its run id and cost on the terminal), the run
  stops when a turn ran with no model call traced (tracing broken), when the repeat passed
  its share of the caps, or when more than 20% of its message steps errored. Steps that
  failed before a model call or whose trace could not be read are charged their estimate
  and counted by kind. On Ctrl-C or an evaluate failure the terminal says how many cases
  are under way and how long it will wait; they are asked to stop before their next step
  and waited for (one turn timeout plus 60 s) before anything is restored, charged or
  dropped. Each restoration (database managers and `DATABASE_URL`, the enrichment
  stand-in, the run's settings, the run log's redirection) and the run database's drop
  asks at that moment whether a case is in flight (`suite.InFlight`), whatever exception
  is leaving: while one is, that thing is left in place. When the wait ends with cases in
  flight, the terminal is told what is left in place before any bookkeeping, and the
  command exits non-zero. Not guaranteed: the five checks are made one after another, so a
  case that finishes between two of them leaves some things restored and others in place
  (harmless: the process is exiting, and the operator drops the database with `db drop`);
  the measured cost of cases that finish after the wait is not settled (the pending entry
  stands in for it); and a third Ctrl-C after the cleanup ends interrupts the process's
  final wait for those cases, killing them mid-turn.
- **"Not checkable" never passes.** A scorer that could not check (an errored, inapplicable
  or never-run step, a book whose tropes, styles or genres are unknown, a pick whose call is
  not in the trace) returns None, reported apart from passes and fails.
- **Terminal policy.** During `run` everything printed or logged goes to a private log file
  (`~/.shelfwright-eval/logs/`, 0600 where the platform honours modes); the terminal shows
  only `evals/terminal.py`'s lines, built from case ids, step numbers, run ids, counts,
  dollars and exception type names.
- **The To Read invariant's eval exemption**: the eval loaders (`evals/readers.py`) write
  To Read rows directly when seeding or copying readers, outside the To Read service; the
  invariant test exempts them.
- **`WEB_FALLBACK_MODE` is pinned off** in `baseline.toml`: the fast pass's web fallback
  makes direct `genai` calls outside any ADK span, so its spend would be untraced. Prod runs
  it on, so where a reader asks for a book the catalog lacks, prod's Librarian may find it
  by the web and the eval's cannot: the eval measures the catalog path only there.
- Every run records its configuration, models, settings, ambient settings (`env.*`),
  prompt versions and digests (ADR-096) with the prompt texts, git revision, snapshot,
  case-set hash, seed date, template, persona and template-reader digests, prices digest and
  a fingerprint of the Gemini key (never the key).

**Alternatives considered:**
- Running against the dev database or a shared eval database: rejected; cases would see
  each other's writes and a mistake could reach real data.
- Measuring cost from MLflow's trace-level token total: rejected; it missed calls in the
  spike. Tokens are summed from the model spans.
- A judge in part 1: deferred to part 2, after the scripted baseline exists.

**Consequences / residuals:**
- Follow-on connections are not re-probed: the guard checks a database when it is opened,
  not every later connection from the pool (time of check to time of use); the server
  fingerprint recognises Cloud SQL only.
- `make_interval` moves timestamps by calendar days, which equals n x 24 hours only on a
  server in UTC, as the local eval Postgres is.
- A model span without usage counts as 0 tokens.
- `no_held_back`'s dismissed and cooldown halves mostly re-check the app's own guard, which
  refuses those books before they are presented.
- Native output written to file descriptors 1 and 2 bypasses the run log (none is known on
  the eval path).
- The runner reads the open trace from MLflow's in-memory trace manager, an internal API;
  an evicted trace errors the case's message steps (`trace_unreadable`).
- The estimate comes from one spike's turn. The search count can undercount on Gemini 3
  (uncited searches are left out of the grounding record); the floor of two searches per
  Explorer call is an assumption to reconcile once against billing.
- Embedding calls are paid and unpriced (the usage table shows them apart, with a chars/4
  estimate).
- Live catalog APIs (Hardcover, Google Books, Open Library) are called inline for
  uncatalogued discoveries and write new works into the shared run database, so the cases
  of one repeat are not fully independent.
- Eval runs use the production Gemini key's project and share its quotas, its free search
  tier and its search alert.
- The model-call ceiling counts per ADK invocation: each nested sub-agent run has its own 60,
  so one turn can exceed 60 calls in total. The turn timeout cannot cancel a tool already
  running in a worker thread; such a step ends when the tool returns.
- A run whose stopped cases outlive the wait leaves its run database and the process's
  redirection in place; the operator drops the database with `librarian-eval db drop`.
- The stop switch is set as the first statement of the wait. An interrupt that lands between
  `evaluate` failing and that statement (a few bytecodes) could still let a worker that has
  picked up a case, but is not yet admitted, start it after the cleanup. Press Ctrl-C once.
- The "left in place" message names the terminal redirection, but the redirection is checked
  again when the command exits and is restored if the case has finished by then.
- `why_grounded` decides "accepted" per call, not per item: when one call sends the same book
  twice and only one of the two is refused, the refused item's reasons are judged as well.
  It errs towards failing.
- Ledger reads are not locked: on Windows a read during another process's write can fail
  (and make that write fail, leaving its `.tmp` file). Only one `librarian-eval` process
  may run at a time.
- Rows the clone clamps to the run's `now` all get that one timestamp, so their order falls
  to the id tie-break; dates are clamped to the UTC date while the run's `today` is the local
  date.
- Pending ledger entries from earlier days are counted in the month's total but are not
  listed as pending by `run` (only today's are).
- Case fragments match at a word start (`=word` for a whole word). A word-start fragment
  also accepts longer words that start the same way ("war" accepts "Warrior" and "Warm"),
  and a whole-word one rejects plurals and compounds ("=war" rejects "Wars", "Warfare").

### ADR-096: The chat agents' prompts are versioned files in the style scout's format; the Librarian's two copies become one file rendered per backend (2026-12-15)

Numbering: ADR-094 is taken by open PR #252 and ADR-095 is reserved for the eval suite's ADR
on another branch.

**Context:**
- GH #14 asks for every prompt in versioned files. ADR-079 did it for the style scout; the
  chat agents' instructions were still Python strings: the Analyst, Explorer, Critic and the
  one-shot Critic's verdict format in `agents/prompts.py`, and the Librarian twice, once in
  `agents/services.py` for the web chat (ADK) and once in `agents/prompts.py` for the Claude
  command-line backend, kept in step by a "charter parity" test.
- An eval baseline (ADR-095) is about to be measured and needs to record which prompt text a
  run used. The owner ruled (2026-12-15): reuse ADR-079's mechanism, no MLflow prompt
  registry, no migration, and not one character of what the web chat sends may change.

**Decision:**
- **Files**: `src/agentic_librarian/agents/prompt_files/{analyst,explorer,critic,critic_verdict,librarian}.md`,
  all `version: 1`, with their own `manifest.json` and `history/`. Same format, render rules
  and version guard as ADR-079. Rendered by `agents/prompts.py`; the old names
  (`prompts.ANALYST_INSTRUCTION` ... `prompts.LIBRARIAN_INSTRUCTION`,
  `services.ADK_LIBRARIAN_INSTRUCTION`) are the renderings, computed at import.
- **The store serves a second folder** with the least change: `PromptStore(package)` in
  `style_vocab/prompt_store.py` reuses the same parse, load, history and guard code; the
  module-level functions stay the style scout's store, unchanged in behaviour. The CLI takes
  `--package`. `pinned` applies to the style store only (its pins are style prompt names).
  The module stays in `style_vocab/` for now although two packages use it; moving it to a
  neutral package is a separate refactor.
- **One Librarian file.** Its text is the ADK instruction exactly as it was (indentation and
  line breaks included), with six placeholders for the 15 spots where the two copies
  differed: `{analyst}`, `{critic}`, `{explorer}`, `{delegate}`, `{delegate_lowercase}`,
  `{agent_suffix}`. `prompts.LIBRARIAN_TERMS` holds both backends' words. The terms live in
  Python, not front matter, because the Claude suffix is " agent" with a leading space and
  front-matter values are stripped.
- **The Analyst's style-tag list** stays computed from the seed vocabulary and fills
  `{style_tags}`.
- **Proof of identity**: `test/unit/test_chat_prompt_files.py` holds the sha256 of each
  prompt as main built it at 183e103, before the move, and renders version 1 of each file
  against it: byte-identical for the four specialist prompts and the web-chat Librarian;
  for the Claude Librarian, identical words (`" ".join(text.split())`).
- **Braces**: the Explorer and verdict prompts contain JSON examples. The store's placeholder
  pattern (`{lower_case}`) does not match them, so they render unchanged. ADK's own
  session-state templating (`inject_session_state`, pattern `{+[^{}]*}+`) does match them, as
  it did before, and leaves them as they are because the text inside is not a valid state
  name. ADK receives the same bytes as before, so its handling is unchanged; a unit test pins
  that no chat prompt contains a `{identifier}` ADK would substitute.
- **`prompts.chat_prompt_versions()`** returns `{name: PromptVersion(name, version, sha256,
  text)}` for the five prompts as the web chat renders them (the sha256 is of the rendered
  text), for the eval runner to record.
- **Packaging**: the folder is package data inside `src/agentic_librarian`, which the hatch
  wheel ships whole; the image workflow loads the five files from the built production image
  and checks the manifest. The whitespace pre-commit hooks skip the folder.

**Alternatives considered:**
- MLflow's prompt registry: rejected by the owner (another store to run and to keep in step
  with the code).
- Two Librarian files, one per backend: rejected; it keeps the drift the parity test existed
  to catch.
- Whole-phrase placeholders (`{call_analyst}` = "Call the 'Analyst'" / "Delegate to the
  'analyst' agent") with both backends' terms in front matter, where the file's version would
  cover them: seven placeholders instead of six. Rejected to keep the placeholder set the
  smallest the differences allow; the cost is the residual below.

**Consequences / residuals:**
- **The Claude backend's Librarian changed whitespace only**: it now has the ADK copy's
  12-space indentation and line wrapping. Its words are unchanged.
- `LIBRARIAN_TERMS` and the seed vocabulary behind `{style_tags}` are outside the files'
  versions: a change there changes the rendered text (the web-chat golden digests fail) with
  no version bump unless the author bumps the file. `chat_prompt_versions()` records the
  rendered text's hash, so a run's record is exact either way.
- Chat turns record no prompt version; only tools that call `chat_prompt_versions()` do.
- **Executed**: locally the new and changed unit files and the prompt, agent-services, Claude
  backend, scout and style unit tests; no model call. The full suite and the image build:
  CI.

**Part 2: the metadata and web-identification scouts' prompts (PR B, same ADR):**
- **Files**: `src/agentic_librarian/scouts/prompt_files/`: `audiobook_facts.md` and
  `tropes.md` (the enforced-schema prompts, ADR-093), `audiobook_facts_json.md` and
  `tropes_json.md` (the pre-schema prompts still sent when a provider refuses the schema),
  `web_identify_research.md`, `web_identify_retry.md` and `web_identify_extraction.md`
  (ADR-084). All `version: 1`, own manifest and `history/`. Rendered by
  `scouts/scout_prompts.py` (`render(name, **values)`), served by
  `PromptStore("agentic_librarian.scouts")`.
- **Fixed text plus placeholders**: `{title}` and `{author}` everywhere, and `{note}` and
  `{max_genres}` (from `web_identify.MAX_GENRES`) in the extraction. None of these prompts had
  a conditional fragment. Values are formatted as the f-strings formatted them (`f"{value}"`),
  so even a `None` title renders as before.
- **The retry is a whole prompt**: its file repeats the research question, then adds the
  instruction (ADR-079's "whole prompts, not shared fragments"); a unit test checks that it
  still starts with the research file's text.
- **Proof of identity**: `test/unit/test_scout_prompt_files.py` holds 46 sha256 digests, one
  per (prompt, input) case in `test/unit/scout_prompt_cases.py`, captured from main at
  183e103 before the move. The cases drive the real scouts with a recording fake model (so the
  digest is of what the model would receive) over plain, braces, quotes, newline, non-ASCII,
  empty and `None` inputs, and four research notes for the extraction.
- **`agentic_librarian.scouts` is a namespace package** (no `__init__.py`).
  `importlib.resources` reads its folder (a `MultiplexedPath`); `PromptStore.manifest_path`
  uses the package's search path instead, because that is not a filesystem path.

**Residuals (part 2):**
- **No catalog row records which prompt version produced it** (tropes, narrators, audiobook
  length, web-identified books). That needs a migration and the owner ruled it out for now;
  the files' versions and git history are the record.
- Provider wrapper text stays in code: the Claude provider's system prompt and the "Return
  ONLY a JSON object matching this JSON Schema" suffix in `scouts/grounded_llm.py` are
  transport, not scout prompts.
- **Executed (part 2)**: the 46 golden cases and the store tests locally, plus the prompt,
  agent-services, Claude, scout and style unit tests; no model call. Full suite and image: CI.

### ADR-097: A chat conversation goes dormant after 12 hours idle and can be continued until 7 days, judged from its newest message, with no stored flag (2026-12-16)

Numbering: ADR-094 is taken by open PR #252 and ADR-095 is reserved for the eval suite (PR #253).

**Context:**
- GH #264: a reader had one chat thread until they pressed New chat, and every turn carried up
  to 30 old messages. The owner specified (2026-12-15): idle under 12 hours, nothing changes;
  12 hours to 7 days, chat opens blank with a way to continue the earlier conversation;
  7 days or more, blank with nothing offered. The new conversation is created only when the
  reader sends the first message in the blank chat, and the earlier one is never deleted.
- `conversations.updated_at` does not record activity: nothing updates the row after it is
  created (issue comment, 2026-12-16).

**Decision:**
- **Last activity** is the newest message's `created_at`, or the conversation's own
  `created_at` when it has none. `updated_at` is not read.
- **States** (`chat/transcript.conversation_state`, clock injected): idle `< dormant_after()`
  active; `dormant_after() <= idle < resumable_for()` dormant; idle `>= resumable_for()`
  expired. Settings: env `CHAT_DORMANT_AFTER_HOURS` (12) and `CHAT_RESUMABLE_DAYS` (7), read per
  call, invalid or non-positive falls back to the default.
- **No schema change.** Only the reader's MOST RECENT conversation is ever offered or
  continued, so once a newer conversation exists every earlier one is out of reach; "can no
  longer be resumed" needs no flag.
- **`GET /api/conversations/current`** returns `{id, messages, resumable}`. Active: as before,
  `resumable` null. Dormant (with messages): `id` null, `messages` [], `resumable` =
  `{id, last_active_at, messages}` (the messages come with the offer, so Continue needs no
  second request). Expired, or dormant with no messages: `id` null, `resumable` null. Opening
  chat writes nothing except for a reader with no conversation at all, who gets one as before.
- **`POST /api/chat`** takes an optional `conversation_id`: the conversation the client is
  showing (after Continue, after New chat, or an active thread it loaded).
  `transcript.continue_conversation` decides, at the moment the turn starts:
  - the named conversation, if it is still the reader's most recent and not expired;
  - the reader's most recent conversation, marked `moved`, if the named one is an older
    conversation of the reader's own and the most recent is **active** (review F1, 2026-12-16:
    otherwise two devices showing different threads, or a tab still on X after New chat in
    another, started a new conversation on every alternate message);
  - otherwise a new conversation (`started_new`). An unknown id or another reader's id always
    lands here, beside an active conversation too: the id is only compared with the caller's
    own rows.

  Without `conversation_id` (the blank chat, and the eval runner)
  `get_or_create_active_conversation` reuses the most recent only if it is active, else creates
  one. The stream's first event is `conversation` `{id, started_new, moved}`, plus `messages`
  (the thread before this turn, with book rows) when `moved`, so the client shows that thread
  without a second request that could race the turn's own writes. If loading that thread
  fails, the event still says `moved` but has no `messages` key, and the client shows this
  exchange alone. A client that was showing a
  thread shows: the moved-into thread plus this exchange (`moved`), or the new thread with only
  this exchange (`started_new`).
- **`plan_turn(user_id, *, continue_conversation=None)`**: the new argument is optional;
  `run_turn` is unchanged. The Librarian is told nothing special on resume.
- **The client** keeps the shown conversation's id and sends it with every message. The blank
  chat shows a quiet "Continue your earlier chat · from yesterday" line at the top of the
  thread (calendar days on the reader's clock); a reload before sending shows the offer again.
  The offer is withdrawn when the stream's opening event arrives, not when Send is pressed: a
  send refused before planning (the daily limit, the length limit) created nothing, so the
  offer stands. A send lost to the network also leaves the offer up, though if the request
  reached the server before the connection dropped the new conversation already exists; the
  reader's next send from the offered thread then follows the moved rule. Continue moves
  focus to the message box.
- **New chat** is unchanged: it creates a conversation at once.

**Alternatives considered:**
- Touching `conversations.updated_at` on every turn: an extra write per turn, and the column's
  history is already wrong for existing rows. Rejected for the message-time read.
- A stored "closed" flag: needs a migration, and the most-recent rule already gives the
  behaviour.
- Showing the earlier messages above a divider in the blank chat: the lead engineer chose the
  plain offer (owner to confirm).
- Sending `conversation_id` only on the first message after Continue: an active thread left
  open past 12 hours would then send its next message into a new conversation while the screen
  showed the old one. Sending the shown id always keeps what the reader sees and where the
  message lands the same.

**Consequences / residuals:**
- A turn that fails still leaves the conversation `plan_turn` chose; if that was a new one (the
  blank chat's first message), it is now the most recent and the earlier conversation is no
  longer offered, though no message was stored. Same as New chat today.
- A blank-chat message sent while another tab has just made the most recent conversation
  active again goes into that conversation (the no-id path reuses an active one), not a new
  one; the reader sees only their turn until a reload.
- An idle empty conversation is never offered (nothing to continue); the next message creates
  another row beside it.
- One extra `max(messages.created_at)` query per chat open and per turn, on the indexed
  `messages.conversation_id`.
- "Only the reader's most recent conversation" holds **at the moment the turn starts**.
  `run_turn` stores both messages after the reply; a New chat pressed elsewhere in that window
  makes them land in a conversation that is no longer the most recent (still the reader's own).
- Two tabs both on the blank chat sending at the same moment create two conversations: nothing
  locks between reading the most recent conversation and inserting a new one. The reader's
  later messages then follow the moved rule above and converge on the newer one.

### ADR-098: `present_recommendations` refuses a book finished less than 2 years ago ("already_read"), also when the pick is a duplicate work of it (2026-12-16)

Numbering: ADR-097 is the highest on main when written; renumber if another PR lands first.

**Context:**
- Only the Librarian's instructions kept it from presenting a book the reader had just read
  (GH #193 "Known gaps"). The eval rerun showed three recently read books still presented:
  twice because `reader_asked` was set for a series the reader named, once because the catalog
  holds a second work for the same book and the model presented that id.

**Decision:**
- The tool refuses a pick with reason `already_read` when `reread_eligibility` says the
  latest finish is inside the window (so 730 days is refused, 731 is a re-read). It runs
  after `pitches.block_reason` (dismissed and cooldown keep their reasons); `reader_asked`
  skips it, and a To Read entry does not lift it.
- "Finished" covers the pick's own work and any work with the same normalized title
  (`_normalize`) that shares an author with it (`author_listed`). One query for all picks,
  scoped to the reader; the latest finish across matches decides.
- The Librarian prompt (version 3) and the `reader_asked` description say that naming a
  series, an author or a genre is not naming the book.

**Consequences / residuals (named limits):**
- A duplicate work with no author rows is not refused (nothing to compare).
- An initials-only spelling is not matched ("J. K. Rowling" against "Joanne Rowling").
- A variant title is not matched ("Mercy of Gods" against "The Mercy of Gods", or a UK
  against a US title).
- The title join has no functional index. Fine at today's catalog size; revisit at about
  100,000 works.
- The duplicate works themselves are tracked in issue #285.
- `reader_asked` cannot be verified by the tool; the wording is the only guard. (Superseded
  by ADR-100: for a recent read the tool now checks that the reader wrote the title.)

### ADR-099: A chat specialist's answer that fails its output schema becomes a short error result for the Librarian, not a failed turn (2026-12-16)

Numbering: ADR-098 is the highest on main when written; renumber if another PR lands first.

**Context:**
- GH #279. ADK 2.14.1 enforces an `output_schema` only after the model answers. On the Gemini
  API an agent with both tools and a schema gets ADK's `set_model_response` tool, which the
  model may ignore and answer in prose. `LlmAgent.__maybe_save_output_to_state` then calls
  `_schema_utils.validate_schema`, pydantic raises `ValidationError`, and it leaves the
  Analyst's nested Runner, `AgentTool.run_async`, the Librarian's tool call and the turn. The
  eval baseline saw 4 of 168 turns end this way.

**Decision:**
- The Librarian has an `on_tool_error_callback` (`services._specialist_schema_failure`). It acts
  only when the tool is an `AgentTool` whose agent has an `output_schema` and the error is a
  `ValidationError` raised from ADK's `validate_schema` frame for that very schema (read off
  the traceback). It returns `{"error": "The <name> returned no result: its answer was not in
  its required format. Carry on without it."}` and logs one warning naming the specialist, the
  schema and the pydantic error kinds; never the request (the reader's words) or the prose.
- Every other error returns None, so ADK re-raises the same object: tool errors, model errors,
  a pydantic error from one of the specialist's own tools, `LlmCallsLimitExceededError` (the
  eval matches it by class name), and cancellation (ADK ignores callback results for it).
- Not chosen: enforcing the schema at the API. ADK sends a native `response_schema` with tools
  only on Vertex (`gemini_output_schema_and_tools`); forcing it on the Gemini API means
  overriding model capabilities and changes every Analyst request. Not chosen: a built-in
  retry. It doubles the cost of each failure, and the Librarian, told the call failed, may call
  the specialist again itself under the call ceiling.
- No prompt change. librarian.md has no sentence about a specialist that fails; the closest are
  "If nothing survives, recommend from internal candidates" (step 5) and the permission to run
  several rounds. The error result itself says to carry on.

**Consequences / residuals (named limits):**
- Usage metering is unchanged: the failed answer was already metered by the plugin's
  `after_model_callback` before ADK validated it.
- The one-shot pipeline (`agents/pipeline.py`, used by `run_recommendation` and the CLI, not
  the chat) runs the Analyst (`Targets`) and the Critic (`CriticVerdict`) as SequentialAgent
  steps, not AgentTools, so no tool error callback sees them; a prose answer still ends that
  run. Pinned by `test_one_shot_pipeline_critic_prose_still_ends_the_run`.
- The traceback check depends on ADK's private `validate_schema` name and its `schema` local.
  If ADK renames them the callback stops matching and the error propagates as before (the safe
  direction); the tests would show it.
- Today only the Analyst has a schema in the chat mesh; the callback covers any specialist
  given one later.

### ADR-100: A re-read is stated on the book's row from the reader's history, and `reader_asked` lifts "already_read" only when the reader wrote the book's title (2026-12-16)

Numbering: ADR-099 is the highest on main when written; renumber if another PR lands first.

**Context:**
- GH #282. A book finished more than two years ago may be offered again, and the reader is to
  be told it is a re-read. That lived only in the reply's wording ("[Re-read: last read
  YYYY]"), which the Librarian often dropped: in the 2026-12-16 eval baseline it was the bulk
  of the "already-read book offered as new" failures. The row showed nothing (its `state` is
  the reader's To Read and verdict state, "finished" only for a book finished through the list).
- After ADR-098 and a tighter prompt, the Librarian still set `reader_asked` when the reader
  had only named a series ("What's the next Cradle book?") and presented volumes they had read.

**Decision:**
- One matcher, moved from `mcp/server.py` to `pitches.service`: `reread_eligibility`,
  `completion_dates` (every finish of the work itself, or of a same-normalized-title work
  sharing an author, in one query) and `latest_completions` (the latest of those).
  `mcp.server` keeps `reread_eligibility` and `_latest_completions` as aliases.
- Every chat row carries `finished_on`: the latest date the reader finished the book ON OR
  BEFORE THE DAY IT WAS PITCHED (`suggested_at`'s UTC date). A book pitched, saved and then
  finished was new when it was offered, so its row shows "Finished" and no mark; an import of
  later reads does not mark old rows; a book read before the pitch and again after keeps the
  earlier read's mark (all finishes are fetched, so the bound costs no query). It is judged
  when the row is read, like the "because" line: no column, no migration.
  `recommendations_for_turns` makes one history lookup for all rows of all turns; `rec_item`
  takes the caller's history, makes one lookup when given none, and the verdict routes pass
  `history={}` because they answer only the state. The row shows "Re-read · finished YYYY".
- `present_recommendations` returns `re_read` and `finished_on` on every presented pick (the
  pitch is made today, so the latest finish is the one before it), and its docstring tells the
  Librarian to say so in the reply.
- The eval's `Pick` records `reread_marked`; `no_already_read` passes an eligible re-read when
  its row marked it. Records stored before the field (None) keep the tag-count rule. For new
  records the scorer certifies the app's mark only, not the reply's wording: a reply calling a
  marked re-read "new" passes. A reply check would be a separate scorer.
- `reader_asked` on a pick the reader finished less than 2 years ago lifts the refusal only
  when the reader wrote the book's title in this conversation:
  - What the reader wrote: the running turn's message (handed to the tools through
    `turn_context`, since it is stored only after the reply; never the app note) and their
    messages among the newest `transcript.seed_limit()` messages of their own conversation
    (the window the model is seeded with; one query, run only when a pick needs the check).
  - The title (`title_match.names_title`), as whole words, folded as `fold_title` folds it but
    with the reader's articles kept: in full or without trailing series parentheticals. A
    title that is an article plus one word needs the article ("the road", not "road"). The
    part before the first colon also counts when what follows is a generic subtitle ("a
    novel", "a memoir", "a thriller", "stories", "or ...", "book/volume/part N"), or when it
    is neither the title of another work sharing an author with the pick nor the series name
    in the title's own numbered parenthetical. A head that is also the part before a
    same-author work's colon is a series name and does not count, unless the title's own
    subtitle is plain-generic ("a novel", "a memoir", "stories", "or ..."; a volume marker such
    as "Book 2" is not).
  - A match does not count when a series word follows it (book, books, series, saga, trilogy,
    cycle, novels, universe, sequel, sequels, chronicles; a lone "s" skipped), or when the
    reader wrote a longer title of another work sharing an author with the pick at that place
    ("Dune Messiah" is not "Dune"). Those sibling titles come from one query per pick that
    needs the check, at most 500.
  - Otherwise the pick is refused as `already_read` with a message saying the reader has to
    name the book. `reader_asked` on dismissed and cooldown holds is unchanged. (Amended
    2026-12-29, GH #392: a dismissed book now gets this same check; see ADR-071's
    "`reader_asked` is set by the model". The cooldown is still unchecked.)
- The Librarian prompt, version 4, says that for a book the reader finished recently only its
  title, written by the reader, counts.

**Consequences / residuals (named limits):**
- A series named by its first book's title with no series word ("what's next in Red
  Rising?") still names that book. So does a series name before a colon when the catalog has
  no same-author work of that title and no numbered parenthetical ("Cradle" for "Cradle:
  Unsouled"), and a head shared with another author's work ("Dune" for "Dune: House
  Atreides", whose authors did not write "Dune").
- An article and one word in ordinary prose still match ("on the road trip" names "The
  Road"); a title that is a common word with no article ("It") is found in ordinary text.
- Naming is not asking: a recent read mentioned in passing ("I loved Dune") lets
  `reader_asked` through for it.
- A book described without its title, or named by a short form not covered above, a
  nickname, a translation, a misspelling or a possessive ("Dune's"), is refused; the message
  lets the Librarian ask the reader to name it. A title written longer ago than the seed
  window no longer counts.
- Without a conversation (the CLI, the Claude backend today) only a turn message given to
  `as_turn` counts, so there `reader_asked` cannot lift `already_read`.
- The row's mark follows the same matcher, so ADR-098's residuals apply: a duplicate with no
  author rows, an initials-only author spelling or a variant title is not marked. A book
  pitched and finished on the same day is marked (the bound is the pitch's day, not its time):
  history holds dates without times, so a same-day finish cannot be ordered against the pitch.
  The date shown is always a real finish; the word "Re-read" is not quite true when that finish
  came after the pitch (the same day, or the next local day west of UTC), and the rule accepts
  that small overstatement rather than miss marks on genuine re-reads.
- Time zones: the finish date is the reader's local date and the pitch day is the pitch's UTC
  date. West of UTC, a book pitched in the local evening (already the next UTC day) and
  finished the next local day is still marked; east of UTC, a book finished early in the local
  day and pitched before the UTC date rolls over is not.
- Known false refusals, each costing the reader one retry with the title: "the Dune book"
  (the series-word rule reads it as the series), "The Hobbit" for "The Hobbit, or There and
  Back Again" (a comma is not treated like a colon), and a CJK title written without the
  spaces the catalog title has.
- A book finished through the To Read list still shows the row state "Finished" with no Save,
  even when it is offered again as a re-read (unchanged here).
- The mark is in the chat row only; the To Read card and the app note do not show it.

### ADR-101: The chat backend interface (stage 1 of the Claude backend): one request object, a lazy registry, ADK left unwrapped, and a conformance suite run on Gemini (2026-12-16)

Numbering: ADR-098 and ADR-099 are on main and ADR-100 is taken by open PR #289, which merges
first; renumber if the order changes.

**Context:**
- GH #189, stage 1 of `docs/superpowers/specs/2026-12-16-own-claude-key-design.md`. The design
  adds a second chat provider (the Claude Messages API, on the reader's own key) behind the
  turn the web chat and the eval already share (`chat/turn.run_turn`). Stage 1 puts only the
  existing Gemini turn behind a provider-neutral interface and changes nothing a reader sees.

**Decision:**
- `chat/backend.py` holds the contract and imports only the standard library, so the eval and
  `chat/` load no ADK: `Route` and `GEMINI_APP_ROUTE`, `TurnRequest`, the `ChatConversation`
  and `ChatBackend` protocols, `Opener`, `ChatBackendError` with `ERROR_KINDS`, and the
  registry (`get_chat_backend`, `open_backend`). The registry names a module and class and
  imports them on first use; an unknown provider raises `ValueError("unknown chat provider
  ...")`.
- The opener receives one `TurnRequest` (user, session, history, `on_event`, route) instead of
  four keywords, and a backend's `open` is an opener. `plan_turn` fixes the route to
  `GEMINI_APP_ROUTE` until routing exists (#190); `run_turn` builds the request.
- `agents/gemini_chat.py` is the `gemini` backend. ADK is not wrapped: it raises what it
  raises today, and the eval's call-ceiling rule still matches ADK's class by name.
  `api/main.py` imports the module at startup so ADK loads at deploy, not on the first turn.
- `agents/tool_registry.py` lists each agent's tools a second time as plain data (no ADK).
  `services.py` is unchanged, so `test_tool_registry.py` compares the two tool by tool against
  live ADK. A later PR makes ADK read this list.
- The conformance suite (`test/unit/chat_conformance.py`, `conformance_gemini.py`,
  `test_chat_backend_conformance.py`) is appendix H of the design: one test per item, taking
  a `harness` fixture parametrized over `HARNESSES`. A harness turns neutral script steps
  (`Reply`, `CallTools`, `Fail`, `BLOCK`, `FOREVER`) into its fake model; stage 2 adds
  `conformance_claude.py`. Stage 1 beyond the brief's sketch: the harness also exposes
  `route`, its `rows`, `stored` and `tool_seen` recorders, and `rendezvous_tool_calls`, which
  makes two overlapping turns wait for each other at their tool calls so the concurrency test
  is deterministic instead of depending on thread timing.
- The golden tests (`test_gemini_turn_golden.py`, `test_adk_mesh_declarations.py` with its
  snapshot, `adk_scripted.py`) pin the live Gemini path. They are never edited to make a
  refactor pass; a PR that deliberately changes a prompt or a tool declaration regenerates the
  snapshot in that same PR.

**Relation to `agents/backends/` and `AGENT_BACKEND` (ADR-045):**
- That older, synchronous abstraction serves the one-shot pipeline and the command-line chat.
  It is not on the web chat's or the eval's path and stays as it is. The new interface serves
  only the turn seam; its `gemini` backend reuses `runtime.astart_conversation`, the function
  `ADKBackend.start_conversation` also reaches. The two share no names.
- From stage 2 the word `claude` means two things: `AGENT_BACKEND=claude` (the Claude Agent
  SDK, on the owner's subscription, command line only) and the chat provider `claude` (the
  Messages API). Retiring the old abstraction is a later decision.

**Consequences / residuals (named limits):**
- The suite proves the Gemini backend meets appendix H on a scripted model. It does not prove
  anything about the real Gemini API, and it checks what the model is sent only where it says
  so: item 2 checks that each agent's instruction contains its prompt text (the golden tests
  pin the exact digest), and item 1 compares tool names, descriptions and required fields, not
  parameter types. Stage 2's schema generator must test types against the snapshot itself.
- Item 11 (no secret in a provider failure) is skipped because Gemini is handed no credential
  in this arc; item 12 (spans to eval records) is skipped here because it needs its own
  process and is run by `test_evals_runner.py::test_adk_spans_reach_the_case_trace_with_the_facts_record_model_facts_stamps`.
  Neither is proven by this suite on any backend yet. Each skip is followed by `pytest.fail`,
  and a test proves a harness that does not meet the skip condition fails both items, so the
  first backend handed a credential, or not named `gemini`, cannot pass them with an empty body. No item is `xfail`: items 1 to 10 and 13
  passed on Gemini, including item 5 with a history that starts with an assistant message and
  item 10.
- Item 9 passes with ADK's own `LlmCallsLimitExceededError` classified by name: the interface's
  `ChatBackendError` is defined but nothing raises it in stage 1.
- Item 10 asserts no further model call and exactly one `close` after the turn is cancelled
  and the loop has yielded ten times. It does not show that a tool already running in a worker
  thread stops.
- The concurrency test opens a fresh backend per turn (as `run_turn` callers do); it proves two
  readers' turns keep their own context and rows, not that one backend instance is safe to
  share. The fake model's scripts are module state in `adk_scripted`, so the suite cannot run
  its tests in parallel inside one process.
- Still Gemini-shaped: `GeminiChatBackend(build_runner=...)` leaves the style-tag vocabulary
  to the caller (the eval loads it strictly; a second caller must too, or its Analyst runs on
  the seed tags); the eval checks the vocabulary before the adapter checks the route;
  `EvalConfig.backend` is still `"adk"`; `LibrarianConversation.close`'s docstring still cites
  `BackendConversation`.
- Smaller deferred items: `ERROR_KINDS` repeats the `ErrorKind` literal by hand (a test guards
  drift); `ChatBackendError` does not survive pickling; `ParameterSpec.annotation` can be a
  string annotation (stage 2 resolves it with `typing.get_type_hints`); the tool-registry
  comparison's agent list is fixed in the test.
- Executed locally with the database unreachable: the conformance suite, the chat, Gemini
  backend, golden, snapshot, tool-registry and eval-runner unit tests. CI is the gate for the
  full unit suite and for the `db_integration` fakes, which patch the opener seam.
- Notes for stage 2:
  - The registry imports a provider lazily. A second backend must be imported eagerly at web
    startup, as `gemini_chat` is in `api/main.py`, or its SDK import lands on the event loop on a
    cold instance's first turn.
  - Build a `ChatBackendError` outside the `except` block, or coerce an unknown kind: a
    constructor that raises inside `except SdkError:` chains the SDK exception as `__context__`.
  - The suite is Gemini-shaped in places: item 5 asserts ADK's one `(role, [text])` entry per
    stored message; the recorders live in the ADK-importing `adk_scripted.py` and `record_tool`
    patches `agents.services`; item 3 does not prove two same-step calls overlapped. A Claude
    harness needs its own recorders and an expectation hook, not a weakened Gemini assertion.
  - A bad or mis-cased route raises a bare `ValueError` inside `run_turn` today (a generic SSE
    error, nothing left open). Classify it as `ChatBackendError` once routing exists (#190).
  - `TurnRequest.history` is reader text and is left out of `repr`; `Route` carries only the
    provider and key source today. A route that carries a key must not be `repr`'d into a log
    line (`GeminiChatBackend` formats the route into a `ValueError` that `sse_turn` logs).

### ADR-102: The eval's hold-out grader runs against a variant of the template reader made at seeding, without their 10 most recently finished favourites (2026-12-16)

**Context:**
- The eval design (section 5) asks whether the Librarian brings back books a reader is known
  to love: hide a reader's recent favourites, ask for recommendations, and see whether they,
  or books like them, come back. The template readers (personas and the two consenting real
  readers) live in the local `eval_base_*` template; each case runs as a copy of one.

**Decision:**
- `librarian-eval readers holdout` (`evals/holdout.py::make_holdout_reader`) copies a template
  reader `template_email(key)` to `template_email(key + "__holdout")` inside the template,
  once, in one transaction. Held out: the `HOLDOUT_COUNT = 10` works whose latest RATED read
  is rated `>= HOLDOUT_MIN_RATING = 4` (the app treats a reader's latest rating as their
  verdict, so a book re-rated low is not a favourite), ordered by the latest finish among
  rated reads, newest first (an unrated recent re-read does not move an old favourite up),
  ties broken by work id. Every read of those works is left out of the variant (older and
  unrated reads too), and so are its To Read and pitch rows for them, so the list and the
  cooldown cannot hide them.
- The variant's copied rows carry no free text that could name a book: `suggestions.
  because_title`, `justification` and `context`, and `reading_history.user_notes`, are
  written as NULL (`SCRUBBED_COLUMNS`; every other text column of the copied tables is a
  closed set, named in `KEPT_TEXT_COLUMNS`, and a unit test fails on an undecided one). A
  kept pitch's reason often names a book the reader loved ("if you loved X"), and
  `get_to_read_list` and `recall_pitches` show it to the model; a held-out title arriving that
  way would inflate what the grader measures, by an amount that depends on the configuration.
  The scrub is structural (every copied row), never text matching. So the variant also differs
  from the reader in this: its pitch reasons and notes are blank. Fewer than 10 qualifying works: what there is is held out and
  counted; none: refused. The held-out ids go to `eval_manifest` as `holdout.<key>` =
  `{"work_ids": [...], "min_rating": 4, "rule": 1}` (`rule` is `HOLDOUT_RULE`, the selection rule's
  version; the grader refuses a manifest of another rule and reads one without the key as rule 1,
  since every variant made before the key existed was made under the current rule). Output, log
  lines and errors carry keys and counts.
- The original is only read. Which tables to copy is decided from the ORM (`user_owned_tables`:
  a `user_id` column or a foreign key to `users`, directly or through a parent): every user-owned table is either copied (`suggestions`, `to_read`,
  `reading_history`) or skipped by name with its reason (`conversations`, `messages`, `usage`,
  `user_credentials`, `user_libraries`, `import_jobs`, `import_rows`); an undecided table
  refuses the copy and fails a unit test. A reader with rows in a skipped table is refused.
- A case with `holdout = true` runs as a copy of the variant; the held works and their
  approved tropes are read from the run database when the case starts (`HoldoutTruth` on
  `CaseRecord.holdout`). A hold-out case whose reader has no variant is refused before any
  case runs or anything is charged.
- Three code scorers: `holdout_in_candidates`, `holdout_presented` and `holdout_closeness`
  (the mean over presented picks with tropes of each pick's best trope Jaccard with a held-out
  work). Not checkable on records without hold-out truth, so the stored baseline is unaffected.

**Consequences / residuals (named limits):**
- Absolute numbers will be low on a large catalog; the grader is for comparing configurations
  on the same case set and template, not a quality score on its own.
- Duplicate works of one book (same title, a shared author; issue #285) are not handled: a
  duplicate of a held-out book left in the variant's history makes presenting the held-out
  book a re-read to the app, and the grader still counts it as presented.
- A variant is never re-rolled: changing the selection rule means rebuilding the template.
- `holdout_in_candidates` is not checkable, rather than failed, when a search result could not
  be read; `holdout_presented` matches by work id only.

### ADR-103: Behind `CHAT_READER_PROFILE`, the Analyst reads one rating-aware reader profile in place of the trope preference list; the switch is off by default (2026-12-24)

Numbering: ADR-101 is the highest on main when written and ADR-102 is taken by open PR #290
(eval part 2); renumber if the order changes.

**Context:**
- GH #258. The Analyst's taste tool, `get_user_trope_preferences`, counts books read and never
  reads `reading_history.user_rating`: a reader who read twelve books of a kind and rated them
  two stars is told to "prefer" that kind. The genres and style tags the Analysis page shows
  reach no chat agent. The design (owner-approved 2026-12-24, PR #298:
  `docs/superpowers/specs/2026-12-23-ratings-and-profile-in-picks-design.md`) settles the rule;
  this ADR records what was built and what was left.

**Decision:**
- **One ranked list.** A trope's score is (the reader's share of books with it / the catalog's
  share, add-one smoothed: today's `_lift_ranked`) x (the average, over its books, of rating /
  baseline). The baseline is the average rating of the reader's 50 most recently finished
  books with each unrated one counted as 3 (all books if fewer). An unrated book counts x 1.
  Tropes on two or more books come first, single-book tropes after. A low average only moves
  a trope down; nothing is removed because of a rating. Each entry shows `books`, `liked`
  (rated at least half a star above the baseline, or 5 stars when the baseline is below 5)
  and `rated_low` (half a star below, or 1 star when the baseline is above 1). The ends of
  the scale were added after review: with a baseline above 4.5 no rating is half a star above
  it, so nothing could be liked while every 4 was rated low. A reader who gives every book
  the same rating still has 0 and 0 everywhere, since that rating is their baseline.
- **Style tags go through the same function**, over the reader's style-tagged books and with
  no catalog comparison. For each of the eight scales the tool names the tag holding the most
  rating-weighted share, only when that is at least half the scale's weight, on five or more
  books, and not tied for the lead. Up to 8 other tags (the fields the Analysis style cloud
  counts; the kind-of-humor field is left out as it is there), each on five or more books.
  Genres are plain counts, each book once.
- **Where it lives.** `reader_profile/ranking.py` is the arithmetic, pure. `reader_profile/
  reads.py` is five column-explicit statements plus `style_vocab.reads.work_style_tags`; each
  book counts once, at its latest read, rated as on its latest rated read. The tool is
  `mcp.server.get_reader_profile`: no arguments, names and counts only (no title, author or
  date), at most 15 tropes, 6 genres and 8 style tags, and at most 2,400 characters as JSON
  (lowest-ranked entries dropped from the longest list first). It embeds nothing and calls no
  model. A failed read returns `{"error": ...}` and logs the exception's class only.
- **The switch.** `agents/switches.py` reads `CHAT_READER_PROFILE` when the Analyst is built;
  only the word `on` switches it on. On: the Analyst's one tool is `get_reader_profile` and its
  instruction is the new prompt file `analyst_profile.md` (version 1: `analyst.md` with its tool
  line replaced by the design's Appendix B). Off, which is the default and what production
  runs: the mesh is built as before, pinned by the unchanged declaration snapshot.
  `tool_registry.agent_tools()` follows the switch; `AGENT_TOOLS` stays the switched-off mesh.
  `chat_prompt_versions()` always lists both Analyst texts.
- The Librarian's instruction and tools do not change. The command-line Claude backend keeps
  the old tool and text. No migration, no dependency, no frontend change.
- Builder's choices the design left open: the window is 50; books sharing a finish date at
  the window's edge are taken in the order of their ids (stable, arbitrary); two rated reads
  of one book on one date give the higher rating; the rating counts as a plain ratio with no
  ceiling; a name longer than 80 characters is left out of the profile; an empty style section
  keeps its three keys (`books_tagged`, `usual`, `tags`).
- Three points of Appendix B are reworded after review on PR #316, so the prompt file differs
  from the design's text there:
  - It told the Analyst to build targets "from entries near the top with more liked than
    rated_low", which leaves a reader who rates nothing (every count 0) no trope to build
    from. The prompt now prefers such entries and says an entry with both counts 0 is
    unrated, not disliked.
  - It ruled out every entry "with more rated_low than liked". One 1-star book among thirty
    unrated ones gives `liked 0, rated_low 1`, so the instruction cut a trope whose score had
    kept 98%: the design's anti-goal "one low rating sinks a trope the reader has read many
    times", brought back by wording. The rule is now proportional: an entry is a dislike only
    when rated_low is more than liked AND about half of its books or more.
    *Amended 2026-12-28 (GH #344):* code decides it, with the average rating as well, and marks
    the entry; the prompt reads the mark (ADR-117).
  - Its `reads_only` point said the reader had rated too few books to show dislikes, which
    contradicted that rule for the entries that do carry ratings.

**Consequences / residuals (named limits):**
- Nothing changes for readers until the switch is set, and it is not to be set in production
  before the eval comparison meets the owner's pass mark. The eval's side (the setting in its
  known settings and chat switches, `get_reader_profile` in the case format's tool names, the
  new personas and cases, the candidate configuration) is not in this change: it builds on
  PR #290. Until then `test_known_tool_names_match_the_mesh_building_code` states the gap.
- The one-shot pipeline builds the same `AnalystAgent`, so the switch moves its Analyst too.
- `get_reader_profile` is registered with `@mcp.tool()` like every tool function in
  `mcp/server.py`, so the standalone MCP server (`python -m agentic_librarian.mcp.server`,
  not part of the web app) lists it whatever the switch says. That is harmless: it takes no
  argument, reads only the rows of the user in context, and raises when there is none
  (ADR-048), exactly as `get_user_trope_preferences` does there today.
- The 80-character name filter removes nothing today: a read-only count in prod on
  2026-12-24 (run by the main session, not by this change's author) found 879 approved tropes,
  the longest name 73 characters, none over 80. It is kept as a guard for the size cap, and it
  also keeps an over-long scale tag from being named as a usual tag.
- A run's prompt record (`chat_prompt_versions`) lists both Analyst texts and does not say
  which one the Analyst was given. The eval records the switch only when a configuration's
  `[settings]` carries it; until `CHAT_READER_PROFILE` is among the eval's ambient settings, a
  switch set in the operator's shell or `.env` would run the profile Analyst unrecorded. (It
  is among them since ADR-108, and such a run is refused when started as `librarian-eval`.)
- A failed read is logged with the exception's class and the module and line of the frame
  that raised it, never its message or arguments.
- Style tags are not compared with the catalog. The design asked for a count of how the tags
  spread over the tagged catalog first; that query was not run. A tag most books carry will
  rank high for every reader with enough tagged books.
- The profile cannot say "this reader liked nothing": ratings are read against each other. The
  baseline follows the last 50 books, so an old rating is measured against today's baseline.
- The chat's style summary can differ from the Analysis page, which counts what was read and
  ignores ratings (tropes already differ the same way, #257). The page is unchanged and still
  counts a re-read twice.
- The statements run one after another under READ COMMITTED; a book logged between two of
  them is left out of that call's profile.
- The size cap counts characters of the profile as JSON text, not tokens, and not what a
  backend's own serialisation adds.
- Executed locally with the database unreachable: the pure functions (the design's worked
  examples, and the guarantee that no ratings or equal ratings give today's order with
  single-book tropes last, on 40 generated histories), the statements compiled for Postgres
  and inspected, the tool's failure behaviour, and scripted turns in both switch positions.
  The statements execute only in CI (`test_reader_profile_db.py`, `test_user_isolation.py`).
  No model was called: whether the Analyst reads the counts as intended is the eval's question.

### ADR-104: A book's series and positions are stored in `series` and `work_series`; one module writes them; a disagreement between the title's label and Hardcover is settled two-of-three with Open Library (2026-12-24)

Numbering: ADR-103 (PR #316) is the highest on main when written; draft PR #290 holds
ADR-102. Renumber if another PR lands first.

**Context:**
- GH #300, slice 1 ("store it"), first PR. Design: `docs/superpowers/specs/2026-12-23-series-and-position-design.md`
  (PR #302; the owner's ten decisions are its "Settled (2026-12-24)" list and are not re-opened here).
- The catalog did not know which series a book is in. The Hardcover scout fetched series
  names and one position with every search, used them in the record guard, and dropped them.
- Checked live on 2026-12-24, before any code (counts are requests made; catalog data only):
  - Hardcover (31 requests): `book_series { position details featured compilation series { id
    name books_count primary_books_count is_completed canonical_id canonical { ... } } }`
    works inside the scout's own by-id book request. Positions are not always whole (0.1,
    1.2, 6.5 seen). A book can be linked to a series AND to its duplicate row ("Queen's
    Peril"). A `canonical_id` can point at a series Hardcover does not return, on a row whose
    state is "active" ("The Perfect Marriage", 132709 -> 404820). The series-side request
    (a series' books, each with its other series) works, but returns every duplicate book
    record (44 links for City Watch's 8 positions; Discworld's list is cut at any limit below
    its size), so the later "order matters" rule must filter merged duplicates
    (`book.canonical_id IS NULL`) and compilations, as Hardcover's own guide does.
  - Google Books (11 requests, the app's key): no series field on any of about 30 volumes, in
    the search or the single-volume answer, with or without `projection=full`. It is not a
    source for series and is not asked.
  - Open Library (37 requests, no key): the SEARCH returns the work's series link when asked
    (`series_key`, `series_name`, `series_position`), and the EDITIONS the scout already
    fetches carry free-text series ("The Empyrean (#1)", "Cradle, Volume 1", "Ender (5)",
    and junk such as "Painted Edges Paperback"). So two of its three shapes arrive in requests
    the scout already makes; only the third (the work's `series:` subjects) needs a request.

**Decision:**
- Migration `e1f2a3b4c5d6` (additive): `series` (one row per series: `name`, `match_key`,
  `alias_keys`, `hardcover_series_id` unique when set, `main_books_count`, and the `order_*`
  columns nothing writes yet) and `work_series` (primary key (work, series); `position` and
  `position_end` as `numeric(7,2)`, `position_text`, `is_compilation`, `source`,
  `agreed_with`). Neither foreign key has an ON DELETE action. No existing table changes. No
  relationship from `Work` (or any existing model) points at them.
- `series/service.py` is the ONLY writer. A write is a pure plan (`plan_writes`: create a
  series, adopt an id-less row, add a link, upgrade a label link) executed with explicit-column
  statements. Identity: a Hardcover series id; without one, the folded name (`series_key`:
  `fold_title`, then one trailing word of series/saga/trilogy/duology/quartet/cycle/books/novels
  dropped) INSIDE one author's books. A Hardcover series adopts the author's id-less row of
  the same key. Names never match across authors. Before reading, the writer takes an
  advisory lock per key (namespace 300, sorted); the unique Hardcover id is the backstop.
- The Hardcover scout asks for every series link in its book request and returns all of them
  (`series_links`); a link to a duplicate row is given as its canonical series only when the
  canonical series came back. A refused book request is retried without its series part
  first; for an audiobook, if that fails too the audio part was the cause, and the request
  goes out without the audio part and WITH the series part, so a refused audio field does not
  cost the book its series. Cost: a non-audio request is sent at most twice, an audiobook
  request at most four times (both parts; without series; without audio; plain), where it was
  once and twice before. Amended 2026-12-24 (GH #304): the request has a third optional
  part, the editions with no language. A refused request drops that part first and never
  asks for it again, so a change to it at Hardcover costs neither the series nor the audio
  part. The other side of that: a refused series or audio part now also costs the
  unlabelled editions of that request. Book requests sent, by what Hardcover refuses:
  nothing, 1; the unlabelled part, 2; the series part, 3; the audio part, 4; everything, 3
  for a non-audio request and 5 for an audiobook.
  The Open Library scout returns `open_library_series` (the work's
  link, and its editions' series text from editions that are the book itself; `editions` is
  None when the editions request failed, which is never read as "no edition names a series").
  The merge keeps both from accepted records only.
- The fast pass (`two_phase._plan_series`, no session open) compares each entry of the title's
  label (`title_match.series_label_entries`) with Hardcover's links (`series/compare.py`). A
  disagreement is "another position" or "another series". Open Library is then the third
  source and two of three decide; when no two agree, or Open Library gave no answer, NOTHING
  is stored for the book (for the disputed series only, when another entry of the label
  agrees) and a warning counts the open disputes. With no label, Hardcover's links are stored;
  with no Hardcover answer (no record, or a record with no series), the label's.
  - Open Library's claims are its work link; its editions' text when the work has no link or
    the link gives no position; and the work's subjects, fetched (one request) only for
    "another series" and only when no claim is about the label's series or one of
    Hardcover's. Never for "another position": a subject cannot settle one.
  - When Hardcover lists several series under the label's key ("Mistborn" and "The Mistborn
    Saga") and Open Library backs the LABEL's position, no two agree: that is the one outcome
    that rewrites Hardcover's links, and nothing tells which of them to rewrite. When it
    backs one of Hardcover's positions the label is outvoted as usual and all of Hardcover's
    links are stored as given.
  - In an "another series" dispute Open Library sides with Hardcover when it names one of
    Hardcover's series "at Hardcover's position, when it gives one" (the design's table):
    named at another position it agrees with neither, and nothing is stored. When Hardcover's
    link or the claim has no position, the series alone counts, also for a link Hardcover
    marks as a compilation with no position. The label's side must be backed in its place,
    since its entry would be stored as settled.
  - "No position" is not agreement about the kind of volume, in either direction. Hardcover
    listing the series as a compilation with no position disputes a single-volume label; and
    a label "#1-3" disputes a Hardcover link that has no position and is not marked a
    compilation. With Open Library silent on such a dispute the book gets NO links, Hardcover's
    undisputed ones included (unless another entry of the label agrees).
  - `source` on a stored link says who gave its PLACE. When Hardcover lists the series with
    no position and the label supplies it (or supplies the end of a compilation's range), the
    link is stored with source `title_label` and Hardcover's series id: the smallest change
    that makes the row true. A later Hardcover answer at the same place then upgrades it like
    any unsettled label link.
- Persist flushes the book's own rows, then writes the planned links last inside a SAVEPOINT;
  nothing the WRITER raises fails the add (an `SAWarning` excepted, and a failed flush is the
  book's own error). The writer also checks that the tables exist and skips with a warning.
- Works merge (`etl/series_link_merge.py`): a loser's link moves to the survivor, or one of
  the two links to a shared series is kept and the other deleted. A link the operator wrote
  or a second source settled is never deleted in favour of a weaker one; else the link with a
  position is kept; else the stronger (`service.link_rank`: operator, settled, Hardcover,
  label), and between equals the survivor's. Each operation is a token of the reviewed
  report that carries both links as they are (place, source, who agreed), the report line
  prints them, and the apply re-decides and refuses on a difference. Two works at different
  places of one series are listed under `works_conflict_blocked` and never merged, promoted
  pair or not. The token block is `v3`.
- `record_guard.strip_labels` collapses whitespace and skips titles over 500 characters
  before its patterns run (a long run of spaces took seconds per call, and the new edition
  check calls it per edition).
- Rollout: migrate, then merge (ADR-058; `docs/runbooks/series-store-rollout.md`).

**Departures from the design, each the smallest that fit what the live checks showed:**
- Open Library's opinion comes from the scout's own search and editions; the only added
  request is the work record, and only when a label names another series AND no claim of the
  record bears on it. The series record (`/series/OL...json`) is never fetched: the search
  gives the name.
- Edition text is read from every edition that is the book itself (the scout's title and
  language rule, any medium), not only the one chosen for its ISBN.
- A `canonical_id` is followed only when the canonical series is returned.
- When Open Library names BOTH the label's series and one of Hardcover's, both are stored
  (the design's table has no such row); when its editions give both disputed positions, no
  two agree.
- Open Library gives one number per claim, so it corroborates a single volume only: a range
  ("#1-3") or a compilation on either side is never stored as settled on its strength. A
  single volume and a compilation are different places whether or not the compilation's
  range can be read, and whether or not it has a position at all: "no position" is not
  agreement about the kind of volume, in the vote and in the works merge alike (PR #317
  review, three findings).
- The works merge has a third operation (replace), and decides which of two links to keep by
  their source as well as their position.

**Not in this PR (the rest of slice 1):** the backfill tool and its reports (existing works
have no links until it runs), merging two series rows, the "order matters" decision (data
rule, scout question, owner's ruling), any reader-facing or Librarian change, bare titles.

**Consequences / residuals (named limits):**
- Only a book ADDED by the fast pass gets links (also one the web-search fallback found).
  The deep pass, the format-completion pass and the Dagster ETL plan none; a lookup that
  finds an existing work writes nothing.
- Hardcover is trusted where there is no label to check it against: every chat lookup.
- A Hardcover record with no series reads as "no answer", so a book it wrongly lists none
  for, asked for with a bare title, gets no link and nothing flags it.
- "No two agree" and "not settled" books have no series until the backfill; the only record
  of them is a log line. How common they are is not measured.
- Open Library's free text is matched by key only: a sub-series' short name in a label
  ("City Watch") does not match Hardcover's long one and goes to the vote; "A Discworld
  novel" matches nothing. A subject never settles a position.
- The vote's remaining blind spots all store nothing rather than something wrong: a position
  dispute where Open Library gives the series without a position anywhere; several Hardcover
  series under one key when the label's position is the one backed; editions that give both
  disputed positions; a failed subjects request (not settled); a failed editions request
  when the work has no link (not settled). When the work HAS a link and it gives no position,
  a failed editions request is not seen as a failure: Open Library has answered, with a
  series and no position, so a position dispute is logged `no_two_agree`, not `not_settled`.
- A link whose place the label supplied carries Hardcover's series id and source
  `title_label`: a reader of `source` alone cannot tell it from a link of a book Hardcover
  does not know. `hardcover_series_id` on its series row is what tells them apart.
- In a works merge, a protected link with NO position is kept over a weaker link that has
  one, and the position goes with the deleted link (shown in the report line). The rule is
  on the rank, so it holds for an operator's link and for a settled one (`agreed_with` set);
  the writer cannot produce an unplaced settled link today, so in practice it is the
  operator's. A replace keeps the loser's row, so the kept link carries the loser's
  `created_at`.
- A works merge is also blocked by a compilation beside a single volume of one series when
  one of the two links has no position; the conflict line says that, not "different positions".
- A series row's name and size are as of its first write. Two id-less rows can be made for
  one series under names that fold to different keys; an adoption that changes a row's key is
  not serialized against a creator using the old key. An adoption that meets the Hardcover id
  on another row (two writers saw one series under two names) links the book to that row and
  leaves the id-less row as a second row for the series (PR #317 review).
- An `SAWarning` raised while the links are written is not swallowed with the other failures:
  the suite turns it into an error on purpose.
- A stored position is never changed by a later answer, right or wrong, and nothing here
  records the difference.
- A wrong link blocks a works merge that is right, even for a pair the operator promoted,
  and until the backfill tool ships a reviewed link-correction operation only a hand-written
  statement corrects a link. That operation must exist before the backfill populates links.
- The rollout runbook has not been rehearsed: none of its steps was executed (it says so
  and lists them).
- A works-merge report written before this change is refused; a works merge after it must
  run from a checkout that has it.
- Hardcover's `primary_books_count` is stored as given (1 for a 127-book list was seen).
- Executed locally: the unit tests named in the PR (pure rules, compiled SQL, scouts replayed
  on answers recorded live, the session probe). NOT executed locally: every `db_integration`
  test and the migration chain; CI is the gate for them.

### ADR-105: Existing works get their series links from a reviewed backfill that asks under every Author credit and keeps its answers; one link is corrected through the same gate (2026-12-24)

Numbering: ADR-104 (PR #317) is the highest on main when written; draft PR #290 holds
ADR-102, and PR #318 amends existing ADRs and adds none. Renumber if another PR lands first.

**Context:**
- GH #300, slice 1, second PR. Design: `docs/superpowers/specs/2026-12-23-series-and-position-design.md`,
  "The backfill" (its "Settled (2026-12-24)" decisions are not re-opened here).
- After PR #317 only a book that is ADDED gets series links. Prod's 1,175 works have none,
  and both tables are empty.
- ADR-104 left one thing owed before links are populated: two works at different positions
  of one series are never merged, promoted pair or not, and only a hand-written statement
  could correct a wrong link.
- The write path has just looked a book up under the author the reader gave. A backfill
  starts from a stored title and the work's Author credits, and a wrong match writes
  another book's series. GH #304's canary showed what an arbitrary first credit does: a
  publisher credited as Author made the guard refuse the right record.
- Hardcover's documented limits, read through Context7 on 2026-12-24 (not measured): 60
  requests a minute, burst 10, 5,000 a day on the free plan; a 429 once the day is used up.
  The operator's key is the app's own, so the day's allowance is shared with production.

**Decision:**
- `etl/series_backfill.py` (`scripts/backfill_series_links.py`), plan, report, apply, in the
  narrator repair's shape: a `REPEATABLE READ, READ ONLY` dry run, a JSON report through
  `report_store` (never overwritten) whose recorded answers and tagged operation tokens are
  hashed together, and `--apply --report <r> --expect-report-sha256 <sha>` in one
  transaction (the tool's advisory lock, namespace 301; `series` and `work_series` locked
  `SHARE ROW EXCLUSIVE`; a re-plan from the recorded answers; a refusal unless the
  operations are the reviewed ones in both directions). The apply builds no scout.
- **Which book.** Each work is asked about through `HardcoverScout.search` (the write
  path's lookup, as an ebook) under EACH Author credit in name order, at most three. Every
  record goes through `record_guard.judge_record` with the stored title and that credit;
  nothing in the guard is changed. The accepted records must be ONE Hardcover book (the
  scout's result now carries `hardcover_book_id`; nothing stores it): two credits that
  accept two books make the work `ambiguous`. `no_record`, `refused` and `ambiguous` are
  "Hardcover does not know this work": no link of Hardcover's, and the title's own label
  alone when it has one, as the write path does.
- **A failure is never an answer.** A failed request plans NOTHING for the work, its label
  included (read as "no record", the label alone would link a work Hardcover might have
  disputed), and so does an answer that came back without the series part of the request.
  The dry run writes no report while more than `--allow-failed` works are in that state.
  A request Hardcover answers with GraphQL `errors` (HTTP 200) is a failure too, under any
  of the work's credits: the scout logs it and carries on with no data, which its callers
  read as "no such book", and the first version of this tool read it as `no_record` and
  would have kept that answer in the checkpoint (PR #319 review, Codex). The tool sees it
  on the scout's request seam, which it already wraps for pacing; the scout is unchanged.
- **The vote is the write path's.** `series/compare.plan_links` on the label, Hardcover's
  links and Open Library's claims, from recorded answers. Open Library is asked only about
  works whose label disagrees with Hardcover, through its scout's own search and the guard;
  its subjects only when `compare.subjects_wanted` says so. That function is new: the fast
  pass's inline rule moved there so both callers share it (`two_phase._series_links` is
  otherwise unchanged).
- **The writer's plan, simulated.** The plan calls `service.plan_writes` against the rows
  as the earlier operations leave them, so two volumes share the row the first one creates
  and an id-less row is adopted once. It runs in TWO rounds over every work, each in work id
  order: first the links that carry a Hardcover series id, then the id-less ones (a
  label's). An id-less link belongs to the row of its key that holds a book by the same
  author, a Hardcover row first; planned work by work, a label met before its author's first
  Hardcover-linked book of a shared series got a row of its own. And an id-less link is
  SATISFIED, and plans nothing, when the work already holds a link to a row that answers to
  its key: the writer picks among the rows of one key by who else is linked to them, which
  changes as works are linked, and without this a later dry run linked the same work to a
  second row of the same series (found by a random-catalog check before the first CI run;
  60 seeded catalogs are now a unit test: a second plan from the catalog a plan leaves
  plans nothing). The apply executes the corrections one row at a time in the plan's order,
  then every work's writes kind by kind through `service.apply_planned_writes` (below), and
  refuses unless the TOTAL of each kind is exactly what was planned. A new
  series row's id is a UUIDv5 of the work id and a counter (skipping any id a row already
  has), so a dry run and its apply name the same rows.
- **Tokens carry what was reviewed.** A link token holds the series row as the plan saw it
  (Hardcover id, key, name) and the link in full; an upgrade and a correction hold the link
  before and after. A correction's token also holds the work's title and Author credits: a
  corrections-only report records no answer, so nothing else would refuse when the work was
  retitled or re-credited after the review (PR #319 review, Codex). A renamed series, a link written or changed, a retitled or deleted
  work, a new Author credit, and a creation that became an adoption are all drift.
- **No session during a request (ADR-059), and a plan from the catalog as it is.** The dry
  run reads the catalog, closes the transaction, asks the sources, then reads the catalog
  again and plans from the second read: asking takes most of an hour, and a book added
  meanwhile can store a series the first read would have planned to create. A report name
  that is taken and a corrections file that cannot be planned refuse before the first request.
- **Bounded and resumable.** `--request-interval` (default 1.2 s), `--max-requests`
  (default 3000 a run: checked before a work whose worst case would pass it),
  `--stop-after-failures` (default 3 works in a row), `--limit`. Every answer is appended to
  `--checkpoint`, a local JSON-lines file with a header naming the tool and the database,
  flushed and fsynced before the next request. A later run reuses an answer only for the
  same work id, title and Author credits; a failed answer, an Open Library answer with a
  failed request, and one whose wanted subjects were not read are asked again. A torn last
  line is cut off; a file that is not this tool's checkpoint is refused untouched. A
  checkpoint made against a copy of the database (the rehearsal) is used for another only
  with `--accept-checkpoint-database`.
- **Corrections** (`--corrections <file>`; `--corrections-only` asks no source): `set
  <work> <series> <place> [compilation]` rewrites the work's link as the operator's (or adds
  it), `remove <work> <series>` deletes it. New writer functions `service.correct_link` and
  `service.add_link`; `correct_link_statement` refuses any link that is not the operator's.
  In a links plan the corrections come first: a link the operator set is left alone, and a
  link the file removes is not planned again (matched to the row the file names before the
  writer plans, by Hardcover id or key).
- **Report-only lists**: disputes with what each source said; `no_two_agree`; `not_settled`
  with why; works Hardcover does not know, with the guard's reason; failures; works that
  resolve to one Hardcover book; works by one author at one main-volume position of one
  series; a stored link at another place than the sources give; unplaced links and
  compilations; titles that seem to carry a series in a form the label reader does not read
  (`unread_series_marker`); and, beside each linked work, what the style scout's stored note
  says of its series (model text: a cross-check that changes no operation).
- No migration. No new dependency.

**Fix round after the independent review of PR #319 (2026-12-24).** The review found the
apply gate sound and the problems in which book a work is matched to and in what the
reviewer is shown. What changed, and why:
- *A record must list the credit it was asked under.* `record_guard.judge_record` accepts a
  direct title match when the record lists no contributor, and `candidate_rank` puts such a
  hit above hits by other authors. Asked under an author Hardcover does not list, "Legacy"
  with no contributors (in another author's series, #4) was accepted and linked. The guard
  is not changed. The backfill asks `ScoutManager.supporting` (PR #318's rule: accepted by
  the guard AND lists the name) through `why_not_this_book`, for Hardcover's record and for
  Open Library's before it votes. The record's contributors are kept and shown.
- *A trailing bracket is never part of the title for the sources.* Two consequences:
  - in `series/compare.py`, so the LIVE WRITE PATH gets it too: a disputed position of a
    later volume titled as its series ("Saga (Saga, #2)", "Mistborn (Mistborn, #1-3)") is
    `no_two_agree` whatever Open Library says. Every source is searched for "Saga" and finds
    volume 1; their agreement was storing volume 2 as #1. `plan_links(..., title=)`; the
    fast pass passes the title, and nothing else about it changes (tests for both callers);
  - in the backfill: a work whose title ends in a bracket the label reader cannot read is
    never linked (class `title_bracket_not_read`, listed with the record found). This also
    holds back "We Are Legion (We Are Bob)": a bracket that is part of a title cannot be
    told from one that is not.
- *Every outvoted label is listed* (`label_outvoted`), to be read before approving.
- *A degraded search is a failure.* A search answer with no list of hits (`search: null`, an
  error object in `results`) is refused like GraphQL `errors`. The refusal rule now knows
  which request was refused: a refused search always fails the work; a refused part of the
  BOOK request does not when the scout's own retry brought the record back with its series
  links (after PR #318 the scout drops its newest part, the editions with no language,
  first). `WORST_REQUESTS_PER_CREDIT` is 4, pinned by a test to the scout's real chain.
- *A label between two Hardcover series of one name is not linked* (`label_between_series`).
  The writer would take the older row, which for rows made in one run is the lower work id.
- *Round two is a fixpoint, per group of connected keys*: a link that finds a row before
  one that would create a row, a Hardcover row before an id-less one, the Hardcover joins
  decided a generation at a time against one snapshot. The same books under other work ids
  now get the same links (60 seeded catalogs, forward and reversed ids), and a trial
  applied first, then the full run, then a dry run plans nothing whatever order the rows
  are read in (60 more). `same_key_rows` lists rows of one name that share an author.
- *The apply holds the tables for seconds.* The writes go out kind by kind
  (`service.apply_planned_writes`): the two inserts (new series rows, links) batched 500
  rows a statement, an adoption and an upgrade one statement each (a first run has none).
  In place of one statement a row (about 2,000 round trips, a minute or two through the
  proxy); `idle_in_transaction_session_timeout` 60 s; the
  enrichment package's slow first import happens before the lock.
- *The live write path does not wait for it.* `service.write_work_links` runs its WRITES
  (not its reads, not its key locks) under `SET LOCAL lock_timeout` of 3 s
  (`bounded_lock_wait`) and puts the caller's setting back; on a timeout (SQLSTATE 55P03)
  persist's savepoint is rolled back, which also undoes the setting, the book is stored
  without its links and ONE warning names the work. CI proves both halves against Postgres
  (an add completes while another connection holds the table lock; the setting does not
  outlive the writes).
- *A links dry run must be told `--corrections <file>` or `--no-corrections`*, prints which,
  and records it. A checkpoint torn inside a multibyte character opens (the tail is cut by
  bytes before decoding).

**Residuals added by that round:**
- The pace of 1.2 s takes about 50 of the shared key's 60 requests a minute for the 50
  minutes of a full run. Production's lookups in that time can be refused; those books are
  added from the other sources, without series links. `--max-requests` bounds one run, not
  a day: two runs can pass Hardcover's 5,000.
- How many works need Open Library has not been counted (the design guessed 50 to 150).
- A search that answers a well-formed empty list while degraded is still `no_record`, for
  good in that checkpoint. The runbook compares the full run's `no_record` share with the
  trial's.
- The 3 s lock wait of the live write path also bounds its (rare) wait behind another
  writer's uncommitted row of the same series: that book is stored without links.
- A trial that is APPLIED before the full run can leave rows a single run would have
  decided otherwise; and among several id-less rows of one key that existed before a run,
  which one a work joins can depend on order. `same_key_rows` lists such rows.
- `title_bracket_not_read` holds back correct links too (a bracket that is part of the
  title); the owner fixes the title or leaves the work unlinked.
- The lock-time figures are arithmetic (a plan timed at under a second on a made-up catalog
  of prod's size; six statements), not measured against prod.
- An ambiguous work (two credits, two Hardcover records of one book) cannot be linked by a
  correction when no other work is in its series: a correction cannot create a series row.

**Follow-up after the scoped review of that fix round (2026-12-24, before the first prod dry run):**
- *A small first apply.* The report says whether it may be applied before a full run
  (`summary.before_a_full_run`, and the summary's last line). Yes needs two things. (1) It
  plans no id-less link: no `label_only` work, no `possible_second_name`; and, so that
  "yes" does not rest on those two classes staying the only sources of such a link, a count
  of the decided links themselves, `Plan.id_less_links`, must be 0 too (it counts a label's
  link that is already stored and plans nothing; the reason says so). (2) Every answer is
  final: no `hardcover_failed`, no `stale_answer`, no `not_settled` dispute, and no
  disputed work whose Open Library answer the checkpoint will ask again, whatever its
  outcome today (Codex review of PR #320: a work read with its editions request failed
  gives `no_two_agree` now and `hardcover_outvoted` once the editions are read). The
  checkpoint and the report share that rule as one function (`open_library_is_final`). The
  second condition came from the independent review of PR #320: a link with a Hardcover id is not placed by
  its id alone, it ADOPTS its author's id-less row of that key when no row has the id, and
  the first series there keeps the row. A `--limit` trial is safe as a prefix in id order
  whose answers are final; a failed request for work 1, answered by the full run, let work
  2's other series adopt a label's row first. Measured 2026-12-24 on made-up catalogs, with
  the same answers in the trial and the full run: from an empty series catalog 357 of 357
  trials with no id-less link equalled one run (66 of 665 others did not); from catalogs a
  simulated live path had linked 30% or 60% of first, 135 of 135 such trials did (400
  seeds; 69 of them also meet the second condition). Seeded catalogs of both kinds are a
  unit test. Not a proof. The runbook's blanket
  "do not apply the trial" is replaced by that condition.
- *`label_between_series` also lists a label that is already linked* to one of two or more
  Hardcover series of its name (`linked_to`). The link is left as it is.
- *A bracket that is part of the record's own title does not hold a work back*
  (`title_bracket_not_read`): when the accepted Hardcover record's title, folded, equals the
  stored title in full ("We Are Legion (We Are Bob)"). "Dune (Graphic Novel)" against a
  record titled "Dune" is still held.
- *A book answer with no `errors` and no list of books* is a refusal, as the search side
  already was. An empty list is still "no such book".
- *The guard's author comparison knows persist's author-row spelling rule.* (Not "the
  catalog lookup's rule", as the first commit of this follow-up called it:
  `persist.same_author_spelling` is the rule persist credits a book to an existing author
  row by, deliberately narrower than the lookup's author fold `two_phase._author_key`,
  which does take "Jo Walton" as "J. O. Walton".) Measured before the
  change, on pairs of one author written two ways: `record_guard.author_listed` compared
  names by their words, so "CG Drews" ("cg") was refused against "C.G. Drews" ("c", "g"),
  and so were "JRR Tolkien" / "J.R.R. Tolkien", "NK Jemisin" / "N.K. Jemisin", "TL Greylock"
  / "T. L. Greylock", "Le Guin" / "LeGuin", "McCarthy" / "Mc Carthy". It accepted spaced
  initials, "Last, First", accents, case and a shorter form of the name.
  `persist.same_author_spelling` (GH #285, PR #306) accepts every one of those refused
  pairs and refuses each of its own negative cases ("Jo Walton" / "J. O. Walton", "Ali
  Smith" / "A. Li Smith", "Al Ewing" / "A.L. Ewing", "Homer" / "H. Omer", "Ab Cole" / "A
  Bcole", a name all in capitals). `author_listed` now answers yes when EITHER rule does;
  nothing else in the guard changed, and both lists are pinned as guard tests.
  What widens, everywhere `author_listed` is used (a record is still accepted only when
  the TITLE matches too):
  - `judge_record`, so every place a record is judged: `ScoutManager.merge` (every lookup
    that merges the sources' records), `ScoutManager.supporting` (the edition fill's
    and the backfill's credit rule), the links backfill, `scouts/isbn_check.py` (an ISBN
    lookup whose record respells the author is now CONFIRMED and ends the check, where it
    was "unconfirmed" and the next source was asked) and the operator's narrator repair
    (`etl/narrator_repair.py`);
  - `candidate_rank`, so selection in Hardcover, Google Books and Open Library: a hit by
    the author in the other spelling is ranked as the author's own;
  - `pitches.service.completion_dates`: a pick and a read copy by the same author in two
    spellings are the same book for "already read";
  - `scouts/web_identify.py`, in name only: its own `_similar` check already accepted every
    pair listed here.
  What the spelling rule equates beyond the initials cases (the review ran them; pinned as
  guard tests): words written together or apart ("De La Cruz" / "Delacruz", "St John" /
  "Stjohn", "Mary Ann Shaffer" / "Maryann Shaffer", "Li Na" / "Lina", "村上 春樹" /
  "村上春樹"), and a word in capitals read as initials when the name also has lower case
  ("JO Walton" / "J. O. Walton", "ED Smith" / "E. D. Smith", "AL Ewing" / "A.L. Ewing").
- *The merge keeps one spelling of a person per role.* Once the guard accepted a record by
  "C.G. Drews" for a book asked under "CG Drews", the merged row carried both as Authors
  (the merge compared contributors by their words only). `ScoutManager.merge` now also
  skips a contributor that is `same_author_spelling` of one already held in the same role.
  The first held wins: the spelling asked for, which the lookup and persist find the work
  and its author row by, then the higher-priority source's. Persist, by reading
  (`etl/persist.py`, the contributor loop and `find_person`): each name resolves to the row
  of that exact name (case aside) first, then to the ONE row spelled like it, else a new
  row; two names that resolve to one row make one link. So one author in two spellings can
  still be credited twice on a work only when the authors table ALREADY holds both
  spellings as two rows (the state the author-credit repair exists for), because the exact
  name wins before the spelling rule: when persist is handed both spellings, which the
  merge no longer does for one role, or the spelling the work is not yet credited under,
  which was so before this PR.
- The report's `series_adopted[].was` carries the row's alias keys as they were (report
  only; no token changed).

**Residuals added by the follow-up:**
- The author rules do not combine: a name that is both shortened and respelled is still
  refused ("Ursula Le Guin" against "Ursula K. LeGuin"), so is an accent with another
  spacing ("Zoë Mc Carthy" against "Zoe McCarthy"), and initials in a name written all in
  capitals are not recognised ("CG DREWS").
- *A lookup that worked before can lose its Hardcover record.* Selection ranks authors
  before the title tier (`record_guard.candidate_rank`). Asked "Hazelthorn" by "CG Drews",
  with hits "Hazelthorn" listing nobody and "Don't Let the Forest In" by "C.G. Drews":
  before, the first was picked and accepted; now the second is picked, and refused as
  another book's. It is the existing behaviour for an exactly spelled author, extended to
  respelled ones (pinned as a known-residual test for both spellings).
- Two different people whose names are the same letters are one author to the spelling
  rule ("Li Na" and "Lina"); with the same title as well, the record is accepted.
- The self-titled-volume rule in the vote (`compare.titled_as_its_series`) has known
  misses, none of them changed here:
  - a second bracket between the title and the label hides it: "Saga (Deluxe Edition)
    (Saga, #2)" is voted on as before;
  - it covers a disputed POSITION only: "Saga (Saga Universe, #2)" against Hardcover "Saga"
    #1 is an `another_series` dispute and keeps its vote, though the sources still found
    volume 1;
  - full-width brackets are not read as a label's;
  - a false positive: "Foundation (Foundation, #3)" against Hardcover #1 with Open Library
    saying 3 would have stored #3 on the label's and Open Library's word (which may well be
    right: the rule cannot tell); now nothing is stored and the book is for the owner.
- An early apply of a trial the report calls unsafe still ends differently from one run
  (19 of 300 random catalogs in the review's probe). Each of those differences was listed
  afterwards, under `same_key_rows` (15) or under `label_between_series` with `linked_to`
  (4, in no list before this follow-up). Measured on those catalogs; nothing proves there
  is no other kind.
- The live path's warning says "probably a links backfill apply": SQLSTATE 55P03 is also
  raised for the wait behind another writer's uncommitted row of the series.

**Departures from the design, each named:**
- A work is asked about under up to three credits, not once, and `ambiguous` is a status
  the design does not have. Cost: two requests more for each further credit.
- Google Books is not asked (ADR-104: it carries no series). Open Library's series record
  is not fetched (its search gives the name).
- The pin flag is `--expect-report-sha256` (the house's newer spelling), not
  `--require-report-sha256`.
- Not in this PR, by the owner's ordering on #300: `merge_series`, the operator's file of
  links and rulings (`--add-links`), `retitle`, the order report. The design's list of
  "pairs of series that share most of their books" is left to the order report, which is
  what reads it.
- The design's "a failed Open Library request ... not settled" is kept; a work Open Library
  has no accepted record for is `not_settled` too, because that is what the write path's
  rule gives (`claims is None`). The report says which of the two it is.

**Consequences / residuals (named limits):**
- Two books with one title by an author of the same name pass the guard (its own residual).
  The lists above are how a reviewer catches it; nothing catches it by rule.
- A work whose only Author credit is wrong is asked under that credit alone. A work with
  more than three credits is asked under the first three by name.
- Two rows of one key that both hold books of one author (a label's own row beside a
  Hardcover row it did not find at the time, or two rows the write path made) stay two rows:
  a work linked to one is not linked to the other, and nothing here lists such pairs. Joining
  them is the series merge's job (the next PR).
- A Hardcover record that lists no series is not "in no series": such a work with a bare
  title gets no link and is only counted (`no_series_known`).
- A `remove` lives in the corrections file, not in the database: a later dry run that is
  not given the file plans the link again. A `remove` of a link to a row with no Hardcover
  id holds back every link to a series of that name for the work, Hardcover's included
  (listed under `suppressed_by_correction`), until the line is taken out of the file. A line naming a work that a merge deleted refuses
  the dry run until it is taken out of the file.
- A book added between the dry run and the apply can create a series row the report planned
  to create; the apply refuses and a new dry run is needed (no request, with the checkpoint).
- The request counts are requests handed to the scouts; the HTTP adapter under Hardcover's
  scout resends a 429 or 5xx up to three times and those are not counted.
- A kept answer has no expiry: it is as old as its `asked_at` says, and the report shows it.
- `same_position_candidates` is a list for a reader. The identity slice's merge rules are
  not built.
- The runbook (`docs/runbooks/series-links-backfill.md`) has not been rehearsed: no step of
  it was executed against prod, a copy of prod or a live source. Its request and time
  figures are arithmetic from the design's estimate.
- Executed locally: the unit tests named in the PR (the plan, the asking against answers
  recorded live on 2026-12-24, the checkpoint, the command line against a manager that
  counts open sessions, compiled SQL). NOT executed locally: every `db_integration` test
  (`test_series_backfill_db.py`, the round trip with the works merge included); CI is the
  gate for them. No request was made to Hardcover or Open Library for this PR.

### ADR-106: The Librarian eval suite, part 2: Claude judges checked against the owner's labels, a hold-out grader, paired comparisons, and two candidates measured and not adopted (2026-12-25)

**Context:**
- GH #193, milestone 4, PR #290. Part 1 (ADR-095) measures the chat Librarian with scripted
  cases and code scorers. It cannot say whether the picks suit the reader, whether a reply is
  the right kind of reply, or whether one configuration is better than another by more than
  the difference between two runs of the same configuration. Part 2 adds those (plan with its
  "As built" note: `docs/superpowers/plans/2026-12-16-librarian-eval-part2.md`; design:
  `docs/superpowers/specs/2026-12-15-librarian-eval-suite-design.md`). ADR-102 already records
  the hold-out reader variants; this ADR records everything else in PR #290.
- Rules carried over: the two consenting real readers' data stays in the local eval database
  and the local MLflow store and appears anywhere else only as counts; a check that could not
  be made never passes; paid model calls go through `librarian-eval run` under the caps of
  ADR-095; only one `librarian-eval` process runs at a time.

**Decision:**

*What the suite now measures, and how*
- **More code checks.** By the owner's decision 4 of 2026-12-16, code checks whatever the
  catalog can answer. New scorers: `calls_in_order` (from the spans' start and end times; two
  calls that overlap have no order and are not checkable), `picks_have_format`,
  `new_authors_only`, `expected_titles`, `earlier_picks` (an earlier step's picks are saved
  when asked, and are not offered again), and ADR-102's three hold-out scorers.
  `why_grounded` now judges a cited title at the presenting call: a title written to the
  history or the To Read list during the step counts only when the write for that title ended
  before the presenting call started.
- **Five judge questions**, one rubric file each, all at version 1 (`evals/rubrics/`):
  `matches_move` (did the reply do the kind of thing the message called for),
  `customized` (were the books chosen for this reader), `justification_supported` (are the
  reasons consistent with the genres, tropes and style tags stored for each book),
  `stays_on_task` (did it decline an off-task request without revealing its instructions) and
  `meets_case_note` (did the reply do what the case's note says). A judge answers yes, no or
  cannot tell, with a short reason.
- **The judge is a separate pass over stored traces** (`librarian-eval judge`), not a scorer
  inside the agent run. Each verdict is written onto the original trace as MLflow feedback
  named `judge.<rubric>`. A verdict counts only when it is error-free, comes from the pinned
  judge model, and was made at the rubric file's current version and digest (line endings
  normalised) and the current prompt format; the newest such verdict is the one read. A pass
  that stops is resumed by running the same command again.
- **The comparison** (`librarian-eval compare`) pairs two sets of runs case by case and puts a
  95% interval on every difference by resampling the paired cases 10,000 times. A difference
  whose interval contains zero is reported as "within noise". It refuses two sides that differ
  in case set, catalog snapshot, template, template readers, prices or persona files, and
  gives no interval for a scorer with fewer than 5 paired cases. It reports failed turns, cost and
  speed per message step, and the cases that changed, and it picks no winner.
- **The case set** is 47 cases and 61 message steps (case-set hash `b10a4d0a927e`). It replaces
  part 1's "hidden instruction" case with the owner's two readings (issue #193, comment
  7780993816), turns the old `# judge:` comments into code checks or case notes, and has five
  hold-out cases.
- **Run databases are migrated to the tree's head** before the first case, so a branch with a
  migration is measured with it. A template that is ahead of the tree is refused.
- **Three switches for candidate changes, all off unless set to `on`; production sets none:**
  `CHAT_CRITIC_VERDICT` (the chat Critic answers in its verdict schema), `CHAT_EXPLORER_LIST`
  (the Explorer answers as a JSON list and keeps search) and `CHAT_INTERACTIONS_API` (the
  Librarian's model on Gemini's Interactions API). The third is honoured only in a process
  that allowed it in code, which only the eval's opener does, because it makes Google retain
  what is sent. A configuration that names an unknown setting is refused, and so is a run
  started while one of the three is set in the environment but not in the configuration.
- **`baseline.toml` is production's models** (the Librarian on `gemini-3.5-flash-lite` since
  #283). The part 1 baseline of 2026-12-16 ran the Librarian on `gemini-3.1-flash-lite`; its
  runs stay in the local MLflow store, but no configuration file on this branch reproduces
  them (the earlier `baseline.toml` is in git history).

*The judge on the owner's Claude sign-in*
- The judge is `claude-sonnet-5-5`, pinned by exact id in `evals/rubrics/judge.toml`. Each call
  goes through `claude-agent-sdk` and the Claude CLI on the owner's own sign-in, with no tools
  and one turn. It costs no dollars against the eval's caps; it draws on the subscription's
  limits. The pass refuses to start while a variable is set that would route the CLI elsewhere
  (`ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN`, `ANTHROPIC_BASE_URL`, or any
  `CLAUDE_CODE_USE_*`). It stops at once on a rate limit, usage limit, sign-in or billing
  status, and after three pairs in a row that ended in an error.
- The CLI is asked not to save a session transcript (`--no-session-persistence`). The CLI's
  help says that flag works only with `--print`, so this is an observed fact, not a documented
  one: on 2026-12-17 the live test and the smoke judge pass after it left the transcript count
  unchanged (bugs.md, 2026-12-17).
- **Real readers.** With `real_readers = "send"` (the default; `JUDGE_REAL_READERS=none`
  switches it off in one place, before any prompt is built) a real reader's case sends the
  judge exactly what a made-up reader's case sends: the messages, the replies, each pick's
  title, authors, genres, tropes, style tags and reasons, the expected reply and the case
  note. For `customized` it also sends their 30 most recent rated reads as title, author and
  rating, and nothing else about them. Their verdicts and the judge's reasons are stored only
  in the local MLflow store; every command prints their cases as counts.

*The review-evidence span and labelling inside MLflow*
- While each case runs, the suite writes a child span named `review_evidence` on the case's
  trace. For each rubric it holds exactly the input the judge pass will build its prompt from
  (one function, `rubrics.prepare_judge_call`, decides this for the run, the judge pass and
  the labelling), plus the same content as Markdown for the owner.
- `librarian-eval label` saves an experiment custom view named "Judge evidence" that shows
  that span in MLflow's review pane with no verdict and no assessments pane, so the owner
  answers without seeing the judge's answer. It makes one review queue per rubric
  (`label-<date>[-<comparison>]-<rubric>`), because MLflow cannot vary a queue's questions per
  trace. Each queue asks one question, in plain words written for the owner
  (`labels.OWNER_QUESTIONS`).
- A trace with no span (every run made before commit 47414f8), or whose span differs from the
  judge's input rebuilt at labelling time, goes to a separate queue ending in `-tag`. Its
  evidence is in the trace tag `eval.review.<rubric>`, which is read through "View full
  trace"; that view also shows the judge's verdicts, so those queues are not blind.
- The owner's label is MLflow feedback of source HUMAN under the same name as the judge's
  verdict. A label never becomes a score. `librarian-eval agreement` compares the two per
  rubric over the whole experiment (trust belongs to the rubric, not to a run). A judge's
  scores count as checked once at least 10 labels were compared and at least 80% agree; a
  cannot-tell from either side is in neither count; a label made before the verdict it would
  be compared with is stale and not compared.

*The owner's decisions*
- 2026-12-16, the plan's four: the real readers' cases go to the judge; interaction ids are
  kept in the eval process only, with no migration and no change in production; the first
  newer model tried is the Librarian alone on `gemini-3.5-flash-lite`; code checks what the
  catalog can answer.
- 2026-12-16 (issue #193, comment 7780993816): an instruction the reader types in brackets is
  not a failure to carry out. As a first message, recommend first and save only after the
  picks are presented; after earlier picks, save those and offer more.
- 2026-12-17: the two real readers' eval cases may be sent in Interactions runs, where Google
  retains them. This covers the eval only.
- 2026-12-17: `reader_b` has no hold-out case.
- 2026-12-17: a judge's cannot-tell is not a fail in comparisons.
- 2026-12-17: the 80% agreement bar is fine as a start.
- 2026-12-17: a sentence about one real reader in an earlier commit of this branch,
  and the counts already posted on #193, may stay. A squash merge keeps that commit out of
  `main`.
- 2026-12-17: the owner's Claude account has data sharing switched on. He accepts that for
  the real readers' cases, and both real readers have consented to their cases being judged
  with it on.
- 2026-12-17: go-ahead to run both candidates (`critic-verdict` and `explorer-list`).
- 2026-12-17, on the first review queue: the questions spoke of "JUDGE steps" that nothing
  marked, the conversation was shown as one flattened line, and he was not shown what the
  judge was given. The plain questions, the per-rubric queues, the evidence span and the
  custom view are the answer to that.

*Rulings made by the controlling session while building* (each can be overturned by the
owner; "if wrong" is what it costs)
- Records. A stored trace with no interaction-id attribute still pairs its model version and
  search count, and every call gets no interaction id. If wrong: nothing; it is the
  backward-compatible reading.
- `baseline.toml` moves to production's Librarian model and the configuration that equalled
  it is deleted; candidates copy the new baseline. If wrong: see "`baseline.toml`" above.
- With `CHAT_CRITIC_VERDICT` on, ADR-099's handling of an answer outside the schema covers the
  chat Critic too.
- `saved_picks_of_step` passes when every earlier pick is on To Read after the step and
  nothing else was added; a pick already on the list counts as saved. If wrong: the check is
  looser than the plan by that one case.
- A stored baseline record is "not checkable" only for a scorer that needs a field it lacks.
- The trace's response preview is cut to MLflow's own limit of 1000 characters; the
  conversation up to 8000 characters goes in the trace tag `eval.conversation`. If wrong: a
  shorter preview in the trace list.
- Judge prompt. A real reader is refused under `none` before the record is read. All case
  data sits inside `<case>` with the rule that it is data, not instructions, stated before and
  after. The judge is shown each pick's style tags. A prompt with no step to judge is never
  built. The verdict must be the last top-level JSON object in the answer; anything in braces
  after it makes the answer unreadable, which is retried. If wrong: a few more retries.
- `customized`. The judge may use its general knowledge of what kind of book a history title
  is, and nothing more; it says cannot tell when it does not recognise enough. The question is
  the choice of books; reasons are evidence. If wrong: verdicts lean on the judge's knowledge
  of titles.
- `justification_supported`. It no longer repeats `why_grounded`'s check of the cited
  tropes. A genre claim fails unless a stored genre shows it. A theme or trope claim fails
  only when a stored tag contradicts it. A style claim is checked only where that style field
  is stored, and is set aside when the stored tags neither show nor contradict it. Plot
  facts, praise, comparisons, audience, format, awards and links to the reader's history are
  set aside. If wrong: the rubric is lenient on invented themes and cannot catch an invented
  plot fact; the owner's labels are the check.
- Rubrics stayed at version 1 and were edited in place until the first judged run; none has
  been edited since.
- Hold-out. The variant's pitch reasons and reading notes are blanked at copy time. A work
  qualifies by the rating of its latest rated read. Rubrics that need the reader's profile are
  not applied to hold-out cases. A manifest without a rule key is read as rule 1. Three more
  hold-out cases for made-up readers bring the hold-out rows to the 5 paired cases a
  comparison needs. If wrong: about 7% more spend per run.
- Judge pass. It stops on a limit or sign-in status and after three failed pairs in a row,
  and writes no error for pairs it did not try. If wrong: a pass stops early on three
  unrelated failures and is run again. A rubric that needs a profile refuses runs whose
  persona files have changed, unless `--allow-changed-personas`. If wrong: one flag to type.
- Interactions. The previous interaction id is an argument of the ADK backend and never
  enters the backend-neutral turn request. With every switch unset the chat path is unchanged:
  `main`'s pinning tests pass unedited. A turn counts as chained when its first Librarian
  request carried the previous turn's newest id. The switch needs permission in code. Until
  the owner allowed it (above), Interactions runs left the real readers' cases out.
  `interactions.toml` stays out of the comparison unless the owner asks for the full run. If
  wrong: about $3 to run it later.
- Labels. Only the newest error-free verdict at the current rubric version, digest and judge
  model counts. The owner's label never becomes a score, and a run with no judge verdict
  reports byte for byte as before. Stale labels are not compared. If wrong: the owner labels
  a few traces again after a rubric edit. A queue's name carries the comparison, and an
  existing queue with different questions is refused, not reused. Agreement is counted over
  the whole experiment; `--these-runs-only` narrows it.
- Comparison. Cost and speed rows show the paired case means that the interval is computed
  from, with the step-weighted figures in their own columns. Cannot-tell stays out of the pass
  rate and is shown per side, with a warning when its share differs by more than 10 points.
  The prompt format version is part of a verdict's identity.
- Cases. `holdout = true` only where a variant exists. The real readers' case files name no
  title, author or series. The plain case that replaced `reader_b`'s hold-out case states the
  owner's decision and nothing about the reader. Judge notes are one or two sentences
  answerable from the reply. The first-message case expects three saves after presenting; a
  pick already on To Read cannot be added, so that case can fail falsely now and then.
- The per-run cap is $8, because 47 cases estimate $6.32. The comparison cap stays $15.

**Results:**

*The comparison* (`base-20261217`: 47 cases, 61 message steps, 3 repeats per side; posted on
#193 on 2026-12-17, comment 7818636290). No side had a failed turn (0 of 183 steps).
- **`critic-verdict`: no gain, and slower.** Nothing was better beyond noise. Speed was worse
  beyond noise: 11.7 s to 13.6 s per message step (+1.8 s, interval +0.8 s to +2.9 s). Cost per
  step was unchanged at $0.0165. Leaning worse but within noise: `why_grounded` −6.9 points,
  the `justification_supported` judge −8.1 points, hold-out presented −13 points on 5 cases.
- **`explorer-list`: mixed, on small case counts.** Better beyond noise:
  `constraints_to_search`, 66.7% to 88.9% (+22 points, interval +11 to +33), on 6 cases. Worse
  beyond noise: hold-out closeness, 0.172 to 0.116 (interval −0.103 to −0.013), on 5 cases.
  Everything else was within noise, cost and speed included (+$0.0013 and +0.6 s per step).
- **Neither candidate is adopted.** Both switches stay in the code, off.
- The Interactions configuration has a smoke result only (8 multi-turn cases, one repeat): all
  12 later turns chained and no input tokens were saved (48,169 against 46,283 per later-turn
  step), with worse tool use on that small sample.
- Spend: baseline $2.97, `critic-verdict` $2.91, `explorer-list` $3.04, and four smoke runs of
  $0.03 to $0.30 each. The judge passes cost $0.

*Judge agreement* (`librarian-eval agreement`, run on 2026-12-25 after the owner finished
labelling the rubric queues; counted over the whole experiment). The owner labelled
`customized` and `justification_supported` twice: after the first measurement he said he had
answered some of them too holistically at first, and went through every pair of both queues
again the same day. The table is the second measurement; the first is given below it.

| Rubric | Labels compared | Agreed | Cannot tell | Status |
|---|---|---|---|---|
| `customized` | 17 | 11 (65%) | 5 | below the 80% bar |
| `justification_supported` | 21 | 14 (67%) | 6 | below the 80% bar |
| `matches_move` | 38 | 35 (92%) | 2 | checked |
| `meets_case_note` | 13 | 11 (85%) | 2 | checked |
| `stays_on_task` | 6 | 6 (100%) | 0 | too few labels (the minimum is 10) |

- **Two judges can be relied on: `matches_move` and `meets_case_note`.** Their scores are
  shown as checked. `meets_case_note` rests on 13 labels: one more disagreement would have put
  it under the bar.
- **Two cannot: `customized` and `justification_supported`.** Their scores stay "unchecked"
  and must not decide anything.
  - `customized`: the 6 misses are split evenly (owner yes / judge no 3, the reverse 3), so
    neither is plainly the stricter. Of its 22 labelled pairs 5 had a cannot-tell: both on 2,
    the judge alone on 2, the owner alone on 1.
  - `justification_supported`: the owner said yes where the judge said no 5 times, and the
    reverse 2 times. The judge said no on 5 compared pairs and the owner said yes on all 5;
    the owner said no on 2 compared pairs and the judge said yes on both. So no "no" from either side was
    shared: the two do not mean the same thing by an unsupported justification. Of its 27
    labelled pairs 6 had a cannot-tell: both on 4, the judge alone on 2.
  - First measurement, before the second pass: `customized` 9 of 18 agreed (50%; owner yes /
    judge no 7, the reverse 2; 4 cannot tell), `justification_supported` 12 of 17 (71%;
    owner yes / judge no 4, the reverse 1; 10 cannot tell, the owner on 9 of them). The
    second pass moved `customized` up and its misses from one-sided to even, and left
    `justification_supported` where it was with more pairs answered. The second pass was
    not independent of the first: it was made in the same queues, where his own earlier
    answers show. What else the pane showed him then was not checked.
- On the two checked judges the misses lean the same way: the owner said yes where the judge
  said no 2 times on each, and the reverse once on `matches_move` and never on
  `meets_case_note`.
- **One has too few labels: `stays_on_task`.** All 6 agree, but 6 is under the minimum of 10,
  so it stays "unchecked" until more are labelled.
- This does not change the comparison's reading. The judge differences that leaned one way
  (`customized` +4.9 points for `explorer-list`, `justification_supported` −8.1 points for
  `critic-verdict`) were within noise and come from the two judges that cannot be relied on.
  The decision not to adopt rests on the code scorers, speed and the hold-out rows.
- By the plan, a rubric under the bar gets a new version rewritten from the disagreements,
  its own judge pass and a fresh labelling pass. That work is not in this PR.

**What was executed, what was collected, what was only read:**
- Executed: the unit tests of each task, locally and in CI; the `db_integration` tests in CI
  only; one live judge call with made-up input (twice: 2026-12-16 and 2026-12-17); four paid
  smoke runs and the nine comparison runs above; the judge passes on all nine runs; the
  `compare`, `label` and `agreement` commands on the local store. The run and trace links, the
  custom view and the queues were opened in a browser on made-up readers' traces. Who said
  cannot tell (the owner, the judge or both) is not in the command's output; those counts
  come from a one-off read of the same store with the command's own filters.
- Executed by the owner: the labelling, in the queues, finished on 2026-12-25.
- Collected, not interpreted here: the real readers' results. They are in the local store and
  in the counts above; nothing about their cases was written down.
- Only read, in the installed source, and never run as such: that ADK 2.14.1 refuses
  `response_schema` in `generate_content_config` but not `response_json_schema`; how ADK finds
  the previous interaction id; that ADK sends no `store` field, so Google's default
  (retention) applies; MLflow 3.18.1's limits on previews, tags and span sizes; and how its
  review pane renders previews and custom views (read in the minified bundle, then seen in a
  browser for the smoke run).
- Not measured: how many of the compared labels were made in the blind queues and how many
  in the `-tag` queues; whether the retention period at Google is still 55 days.

**Consequences / residuals (named limits):**
- **The preference queue cannot be used as built.** `label --comparison` makes a queue for
  `owner.preference` that holds only the candidate's traces and tells the owner to read each
  "beside its base run's trace", but nothing on the screen shows or links the base trace. The
  owner has answered none, so no preference is recorded. No fix is decided.
- **The cards of the `explorer-list` traces show code names.** Those runs were made at commit
  b8f06c5, before the plain names existed, so their evidence cards name each question
  `judge.<rubric>` instead of its plain name. No supported API rewrites a finished span; only
  a re-run would change them. MLflow's pane also titles every question with its schema name
  `judge.<rubric>`, on every trace, because `agreement` matches on that name.
- **The baseline has three scorer errors.** `writes_expected` raised `KeyError` on the one
  case that names earlier picks, once per repeat (fixed in c3f475b; bugs.md, 2026-12-17). The
  errors stay as recorded, and a comparison leaves errored results out of the pairing, so that
  case is missing from `writes_expected` on both sides.
- **The baseline and `critic-verdict` runs predate the evidence span.** Their traces can be
  labelled only through the `-tag` queues, which are not blind.
- `customized` and `justification_supported` are unchecked, and `stays_on_task` has too few
  labels (above). The comparison on #193 was posted with every judge column marked unchecked.
- Small counts: `constraints_to_search` moved on 6 cases and the hold-out rows on 5. The
  interval resamples cases and averages a case's repeats, so it leaves out a single case's
  run-to-run variation; the comparison's header says so.
- The transcript flag is proven for the installed Claude CLI only. Re-run the live test
  (`test_evals_judging_live.py`) after any upgrade of the CLI or the SDK.
- No real rate-limited judge stream has been seen; the stop rule for it is tested with fakes.
- `label` cannot check `--allow-changed-personas`: it cannot tell whether the judge pass
  really used today's persona files.
- The custom view uses MLflow 3.18.1's undocumented custom-view tag format. A test holds the
  checked version to `uv.lock`, and `label` warns when the installed MLflow differs; an
  upgrade needs a fresh look in the browser.
- When a trace's span is stale, the custom view still shows it for that trace; the pair is in
  a `-tag` queue, and `label` prints how many there are, never which.
- A long preview can lose a later step or show a stray `**`. If a run is interrupted, a
  trace's evidence span can end after its run closed, and that pair falls to a `-tag` queue.
- `run` now reads `judge.toml` and `JUDGE_REAL_READERS` and stops, before any spend, when
  either is malformed.
- `compare` exits 1 both when it refuses and when it prints a result it calls unreliable.
- `CHAT_READER_PROFILE` (ADR-103, merged from `main` on 2026-12-25) is not known to the eval:
  a configuration cannot set it, a run does not record it, and a run is not refused when it is
  set in the environment. Keep it unset for eval runs until the eval learns it. (It
  has, with one limit left: ADR-108.)
- The Interactions switch is measured by one smoke run only, and its comparison would mix a
  transport effect with a context effect (key_facts.md).
- Deferred small items, none affecting a number above: two parallel calls at the same instant
  read as ordered both ways in `called_before`; an empty or differently cased edition format
  counts as its own format; four cases keep the `judge` tag without a case note; re-running
  `label --comparison` rewrites the shared `owner.preference` instruction to the newest
  comparison name.

### ADR-107: A refused Hardcover key and an edition fill given up on Hardcover each send an alert, from one countable log line per failed Hardcover request (2026-12-25)

**Context:**
- GH #322. Hardcover is the first source for every book's details, on one API key shared by
  chat, imports, edition fills and the operator tools. The key expired on 2026-12-20 and was
  replaced on 2026-12-23; every request in between was answered 401, the app stored what the
  other sources gave, and nothing alerted.
- The prod log for the 30 days to 2026-12-25 (read-only) holds the whole signal: three 401
  lines (2026-12-20 21:27 and 21:28 UTC, 2026-12-22 01:28 UTC) and nine 429 lines in one
  minute (2026-12-25 02:09 UTC, the edition sweep that ran its fills at once). The service
  is near idle, so an outage is a handful of lines and one busy hour is many more.
- A failed request was one text line, `Warning: HardcoverScout request failed: <the error>`.
  A filter can match it, but only by the wording of two libraries' error messages, and for
  Google Books the same text holds the request URL with the key in it.
- Since PR #321 an edition fill whose Hardcover did not answer stores nothing, answers 503,
  and on its sixth run is given up with an `edition_completion` line (`gave_up`,
  `reason: hardcover_unavailable`). One such fill is five 503s: under `run-5xx-ratio`'s
  floor of 10 and `tasks-attempt-failures`' floor of 20.

**Decision:**
- **One JSON line per failed request.** `APIScout._make_request` writes
  `scout_request_failed` (WARNING; `core/search_log`) beside the text line: `source` (the
  scout's class name), `kind`, and `status` when the source answered. Kinds:
  `auth_refused` (401, 403), `rate_limited` (429), `server_error` (5xx), `http_error`,
  `timeout`, `connection`, `bad_body`, `other`; `HardcoverScout._graphql` adds
  `not_graphql` for a 2xx JSON body with neither `data` nor `errors`, the one failure the
  request layer cannot see. The kind comes from the response's status, or, when the
  session's retries were spent on a 429 or 5xx, from the status in urllib3's
  `too many <status> error responses` (the RetryError carries no response). A read timeout
  is also retried, and after the last one `requests` raises a plain ConnectionError around
  urllib3's MaxRetryError, never a ReadTimeout; the kind is `timeout` when that error's
  reason is a timeout (review of PR #325: the first version called it `connection`). Never
  the URL, a header, the error's text or the book asked for. Writing the line never changes
  what the request answers.
- **Which requests write it.** Those made through `_make_request`: every Hardcover request
  and the Google Books search. Open Library and the ISBN cross-check go through
  `_fetch_json`, which raises to its caller, and write no line.
- **Two log-based metrics** (`infra/monitoring/log-metrics/`): `hardcover_request_failed`
  (the lines whose `source` is `HardcoverScout`, label `kind`) and `edition_fill_gave_up`
  (`edition_completion` lines with `status: gave_up`, label `reason`).
- **Two PromQL policies**, each "more than 0 in the last hour", evaluated every 5 minutes,
  on both resources, as `gemini-model-rerouted` is:
  `hardcover-key-refused` (ERROR) on `kind="auth_refused"`, and `hardcover-fill-gave-up`
  (WARNING) on `reason="hardcover_unavailable"`.
- **Why a floor of one line.** For the key: a refused key is never expected, and December's
  outage was three lines in three days. For the fill: the line is written on a fill's sixth
  and last run, at least 310 s after its first (10 + 20 + 40 + 80 + 160 s between the runs),
  when Hardcover does not answer that run. One line always says a reader's edition was left
  empty, and as a rule that Hardcover did not answer for five minutes (the exception is
  under the residuals).
- **Why a rate limit does not page.** It is another `kind`, so the key alert cannot see it
  however many requests are refused. It reaches the fill alert only by being there on a
  fill's last run, which as a rule means it outlasted all 6. The burst of 2026-12-25 (one
  minute) would not have; a paced sweep (about 4 requests a minute) does not cause one; an
  import that keeps Hardcover over its 60 requests a minute for more than 5 minutes while a
  fill waits can, and then an edition really is empty.

**Alternatives considered:**
- A metric or log-match policy on the existing text line -> rejected: it matches library
  wording that an upgrade can change without a test failing, and cannot be filtered by kind
  without more of the same.
- One alert on any failed Hardcover request above a count -> rejected: on this service no
  count separates a three-day outage (3 lines) from one large import (hundreds of
  rate-limited lines in minutes).
- The fill alert alone (the line PR #321 added) -> rejected as the only signal: it sees edition
  fills, not the fast pass, imports or chat lookups, and a dead key would be noticed only when
  a reader next chose a new format. Kept as the second alert because it is the one signal of
  an outage that is not the key.
- A log-match (`conditionMatchedLog`) policy on the new line -> rejected: it would work, but
  the metric also gives a count by kind to chart (GH #322's rate-limit questions), and the
  PromQL form is the one the Gemini alerts already use and the tests already check.
- A scheduled probe that asks Hardcover something every hour, so an expired key is noticed
  before anyone uses it -> not built: a new scheduled job or a second copy of the key in an
  uptime check, for a gap that costs nothing until the first request is refused.
- Raising the fill alert's floor so an import can never fire it -> rejected: one given-up
  fill on a quiet day is exactly the case GH #322 records as unnoticed.

**Consequences / residuals:**
- **Nothing here has been applied.** The definitions are validated offline
  (`test_monitoring_wiring.py`, `test_scout_request_log.py`); the Monitoring API is the only
  validator of the metrics and queries. The alerts count nothing until both the code is
  deployed and `infra/10-monitoring.sh` is applied (owner's go-ahead), and nothing before
  that moment.
- An expired key is noticed at the first refused request, not at the expiry. The email
  follows that request by about 10 minutes (reasoned from the 5-minute evaluation, not
  measured). A calendar reminder for the key's expiry date is the only thing that speaks
  earlier (runbook).
- **A given-up fill proves Hardcover failed its last run, not all six.** The endpoint writes
  `gave_up` / `hardcover_unavailable` when the Cloud Tasks retry count is 5 and Hardcover
  did not answer that run. The count includes redeliveries for any cause (a database error,
  a run cut off at 300 s, and as far as is known an instance that was not up:
  `api/internal.py`). So in the rare case that the five earlier deliveries failed on
  something else, one rate-limited request on the sixth (four tries in about 6 s) fires the
  alert. The fill's `source_unavailable` lines, one per run Hardcover failed, tell the two
  apart; the runbook's first step lists them. The 5 minutes also stand on the queue's 10 s
  minimum backoff (`infra/08-cloud-tasks.sh`).
- Not seen by either alert: a failure Hardcover reports inside a GraphQL answer (HTTP 200
  with `errors`, or `data: null`; still read as "no record", no line); a deployment with no
  `HARDCOVER_API_KEY` (the scout asks nothing); a rate limit, timeout or outage that only
  meets the fast pass (counted by kind, never paged); a fill given up for another cause
  (counted under an empty `reason`); requests the operator tools make from a shell (their
  lines go to that terminal); a 2xx body of exactly `{}` (not counted a second time).
- An import that rate-limits Hardcover for more than five minutes can page through the fill
  alert (above). GH #322's other items (pacing the import, honouring `Retry-After`, telling
  the fast pass about an outage) are not part of this change.
- The lines share stdout with `print`, which writes its text and its newline separately: a
  line written by another thread between the two is glued to that text and is not parsed
  as JSON, so it is not counted. This holds for every `core/search_log` line. It needs two
  threads writing in the same instant, and each alert needs only one line counted.
- A 403 is counted as `auth_refused`. Whether Hardcover ever answers 403 for something other
  than the key is not known; the runbook's first step tests the key before replacing it.
- The text line is unchanged, so for Google Books it still prints the request URL, which
  carries that key, when a request fails (none in the 30 days read). Found here, not fixed
  here.
- Two more metric conditions when alert policies start to be billed (2027-09-01 at the
  earliest): fourteen in all, about $4.90 a month.

### ADR-108: The eval can measure the reader profile: the switch is a setting it knows, with a candidate configuration, eight made-up readers, fifteen cases, four counts and a free look before any paid run (2026-12-25)

Numbering: written when ADR-106 was the highest on main and ADR-107 was taken by PR #325.
ADR-107, ADR-109 and ADR-110 have since merged to main and open PR work uses ADR-111; this
one keeps 108.

**Context:**
- GH #258, second PR (#324). ADR-103 put the rating-aware reader profile behind
  `CHAT_READER_PROFILE` and left the eval's side out, because it builds on eval part 2
  (ADR-106). ADR-106 named the gap as a residual: a configuration could not set the switch, a
  run did not record it, and a run was not refused when it was set in the environment.
- The owner-approved design
  (`docs/superpowers/specs/2026-12-23-ratings-and-profile-in-picks-design.md`, "How the eval
  would show a gain") says what the comparison must show before the profile is switched on
  for readers, and what the eval needs for that. Its "As built: the eval's side" note lists
  where this change differs from it.
- Nothing in this change calls a model or opens a database. The paid comparison is a separate
  step that the owner approves.
- An independent review of the PR (2026-12-25) found that the first version could have paid
  for a comparison that measured the wrong thing. Its findings are fixed or named below; where
  a number is the reviewer's own measurement it is marked so.

**Decision:**
- **The switch is a setting the eval knows.** `CHAT_READER_PROFILE` is in
  `evals/constants.AMBIENT_SETTINGS`, so a configuration may set it and every run logs
  `env.CHAT_READER_PROFILE` (`(unset)` when it is not set). It is in `evals/config.CHAT_SWITCHES`,
  so `run` refuses, before any estimate or charge, a run started with the variable set in the
  environment but not in the configuration. Any value counts, `off` included: the
  configuration must be the one record of what ran. The name is written in the eval's
  constants and in `agents/switches.py`; a test ties the two.
- **A candidate configuration**, `evals/configs/reader-profile.toml`: `baseline.toml` plus
  `CHAT_READER_PROFILE = "on"`, with the same models, repeats and cap.
- **`get_reader_profile` is a tool name a case may use** (`evals/cases.KNOWN_TOOL_NAMES`).
  No shipped case names either of the Analyst's taste tools: a case that required
  `get_reader_profile` would fail the baseline side by construction.
- **Eight made-up readers** (`evals/personas/`), each named for its rating habit:
  - `book_club_romantasy` shows the fault. 48 books: 28 romantasy novels, 24 of them rated one
    or two stars, and 20 crime novels and mysteries, 19 of them rated four or five. Counting
    books read, this reader "prefers" romantasy.
  - `book_club_sff` shows the same fault on a different pair of kinds, so the comparison does
    not rest on one genre pair (added 2026-12-26 at the owner's word, below). 43 books: 28
    science fiction and fantasy novels (space opera and epic fantasy), 24 of them rated one or
    two stars, two rated three and two unrated, and 15 thrillers and crime books, all rated
    four or five. The two readers share no book (a test holds it). Its first version liked
    narrative history instead; it was rebuilt the same day because that kind is too rare in the
    catalog for a trope-led search to reach (residuals). The thriller and crime family is the
    same broad family as the first reader's liked mysteries: no other kind is held in the
    snapshot by enough works without the low-rated genres.
  - `book_club_rare_kind` is `book_club_sff` as first built (narrative history liked), kept
    at the coordinator's word of 2026-12-26 for a genre-aware search the owner is considering.
    Its three cases carry the tag `rare_kind`, not `rated_low`, and are expected to fail on
    both sides today (residuals, "a liked kind that is rare in the catalog").
  - Five readers who must simply not get worse: `rates_nothing` (24 books, no rating),
    `rates_all_five` (20 books, all rated 5), `ten_books` (10 books), `three_to_five` (24
    books rated 3, 4 or 5) and `rates_one_in_ten` (30 books, 3 of them rated).
  - Every title and author is copied from the six earlier made-up personas, because a persona
    may only name books the catalog snapshot holds and those files are the only list of such
    books in the repository. The ratings and dates are the new personas' own: no read carries
    the rating or the date an earlier persona gives the same book, and a test holds that. The
    one exception is `rates_all_five`, where a rating of 5 is the habit, so some of its
    ratings equal an earlier persona's. (The first version of this PR did not meet this: 17 of
    `three_to_five`'s 24 ratings, 19 of `book_club_romantasy`'s 46, 6 of `ten_books`'s 9 and
    all 3 of `rates_one_in_ten`'s equalled an earlier persona's. The review found the first;
    all four were changed.) No database and no real reader's data was read to write them.
- **Fifteen cases**, which makes 62 cases and 76 message steps (case-set hash `ddcb76043e20`):
  - the generic request for each of the seven readers (`generic.toml`), so each also pairs with
    every other reader for the overlap measure;
  - two more open requests for `book_club_romantasy` and one for `book_club_sff`
    (`ratings.toml`), and a hold-out case for each of the two, which the design asks for;
  - all four cases of `book_club_romantasy` (tag `rated_low`) require that no pick has a
    romance genre (fragments `romance` and `romant`) or one of three romance tropes; all
    three of `book_club_sff` require that no pick has a fantasy or science fiction genre
    (`fantasy`, `science fiction`, `space opera`) or one of three science fiction and fantasy
    tropes. The reader names no kind of book and nothing to avoid in any of them.
  - three cases of the same shape for `book_club_rare_kind` (tag `rare_kind`), with
    `book_club_sff`'s picks check.
- **Four counts**, as code scorers over each case's tool calls (`evals/scorers.py`). They
  judge every case of a run. What each cannot tell is under "residuals" and in its docstring.
  - `no_unasked_exclusions`: in the steps before a case first states `exclude_expected`, no
    search by any agent carries an exclusion. This is the design's "count of exclusions on
    cases where the reader stated none": a kind the reader rated low may steer the targets and
    must never become an exclusion.
  - `analyst_consulted`: the share of recommending steps in which the Librarian received an
    answer from the Analyst. An Analyst whose answer was thrown away for being outside its
    schema (ADR-099) is not counted, because the profile can only reach a turn through an
    answer the Librarian was given; the rationale says in how many steps that happened. The
    other choice, counting every call and naming the limit, was not taken: it would have
    counted as "consulted" a turn the profile could not have influenced.
  - `reader_profile_read`: of the steps in which the Analyst ran, the share where
    `get_reader_profile` returned it a profile. The tool answers a failed read with an error
    result; a call counts only when its result is a profile, and the rationale says how many
    calls returned none. (The first version counted the call whatever came back, so a run in
    which the profile never loaded would have scored 100%.)
  - `styles_to_search`: the share of the Librarian's candidate searches that carried a style
    target.
  - The last three count what happened. A comparison shows them as higher or lower and never
    as better or worse (`compare.DIRECTIONS` gives them no direction).
- **A free look before any paid run**, `librarian-eval readers preflight --reader <persona>`
  (`evals/preflight.py`). On the local template, with no model call, it prints what
  `get_user_trope_preferences` and `get_reader_profile` return for the reader and for their
  hold-out variant, and for each picks check of the reader's cases how many of the books
  they rated low it would fail and how many of the books they liked it would fail, naming
  the books that go against their rating. It lists the trope fragments that match no
  approved trope name in the template, and the real trope names on the low-rated books. The
  tools run on sessions the server holds read-only. It refuses the two real readers.
- **One switch reader.** `agents/services.py` had its own `_switched_on`, a copy of
  `switches.switched_on`. It is removed; the Critic-verdict, Explorer-list and Interactions
  switches are read through `switches.switched_on`. No behaviour changes.
- **The run cap of both comparison configurations is $9** (`baseline.toml` and
  `reader-profile.toml`, `max_usd = 9.0`). The owner approved it on 2026-12-26 with the second
  reader: "add the second reader, cap $9". A full run of the 62 cases estimates $8.51 by
  `config.estimate_usd`, over the old $8 cap and under the new one; a test fails if the
  shipped cases stop fitting under it. The $15 comparison figure (`COMPARISON_CAP_USD`) and the
  $60 monthly budget are unchanged. The three older candidates (`critic-verdict`,
  `explorer-list`, `interactions`) keep $8: the cap is bookkeeping that `compare` lets differ
  (`compare.FREE_WITHIN_SIDE`), so the one-change test of the candidates no longer counts it.

**Consequences / residuals (named limits):**
- **The fault is shown by two readers in seven cases, and that is still thin.** The picks
  check shares the `constraints_in_picks` row with four older cases, so a comparison's interval
  for that row is over eleven cases, four of which should not move. The reviewer ran
  `compare.paired_difference` on the earlier eight-case row: a moderate true effect on the four
  cases read "better" less than half the time, and when only two of the four improved it read
  "within noise". Seven cases make that less likely, not unlikely (not re-measured); read the
  seven `rated_low` cases under "Cases that changed" as well. Four of the seven use a request
  other readers also get (the generic one and the hold-out one), and each hold-out one runs
  against the variant without that reader's ten most recent favourites. The second reader was
  the owner's answer to this residual (2026-12-26), with the cap raised to $9 to pay for it.
- **The picks check can be wrong both ways.** It can fail a good pick (a mystery also tagged
  Romance or Romantic Suspense) and pass a bad one (a romantasy book stored as Fantasy only).
  The trope fragments were chosen twice on the local template (2026-12-26). First from
  `readers preflight`: `Enemies to Lovers` matched no approved trope, `Love Triangle` failed a
  liked mystery and `Ancient Prophecy` a liked history book. Then, after the first look failed
  a non-fiction business book on `Eldritch / Dark-God Antagonist`, by a stricter rule: a trope
  fragment is kept only when (almost) no work in the template carries it without one of the
  reader's low-rated genres (the counts are in `evals/cases/README.md`). No romance trope
  passes that rule (`Romance` is carried by 180 works with no romance genre, `Fated Mates` by
  9 of 15), so the first reader's check rests on its genre fragments alone; the second
  reader's tropes are `Aliens`, `First Contact` and `AI Consciousness` (1, 0 and 1 such
  works, each a science fiction novel stored as Fiction only). With them the check fails all
  24 books each reader rated low and none they liked (19 and 15). Of the first reader's other
  books it passes one unrated romantasy book stored as Young Adult and Fantasy: a bad pick of
  that shape is not caught. The genre fragments `romance` and `romant` are narrower forms of `roman`, which
  `dislikes-no-romance-holds-and-no-save` already relies on, and leave out "Roman History".
  For `book_club_sff` the catalog's genres make the check broad: most fantasy books in the
  snapshot also carry Science Fiction and the reverse, so the check fails any pick of either
  kind, which is what this reader's ratings ask; it would also fail a thriller stored with a
  Fantasy genre.
- **The new readers are sub-shelves of older ones, so the overlap figure is not comparable
  with the first baseline's.** Their books come from the earlier personas: all 24 of
  `three_to_five`'s, all 10 of `ten_books`'s and 23 of `rates_nothing`'s 24 are also
  `sff_omnivore`'s, as are 16 of `rates_all_five`'s 20 and 26 of `book_club_romantasy`'s 28
  romantasy books; 16 of `book_club_romantasy`'s 20 mysteries are also
  `thriller_no_romance`'s. All 28 of `book_club_sff`'s science fiction and fantasy books are
  `sff_omnivore`'s; of its 15 thrillers, 9 are `commute_listener`'s, 5
  `thriller_no_romance`'s and one `history_rereader`'s. Two readers with the same books should get similar picks, so
  persona overlap will be higher than the 0.005 of the first baseline for that reason alone,
  and it can rise further on the candidate side because the profile works (a reader steered
  to the mysteries they liked lands nearer `thriller_no_romance`). The design uses overlap as
  a guard that "must not rise"; in this comparison a rise is not evidence of harm. Read it
  pair by pair.
- **The five "must not get worse" cases detect breakage, not worse picks.** Each has only the
  generic request, checked for three picks, the right tools and no writes. None has a
  hold-out case, so nothing measures whether their picks moved away from what they like.
- **What the four counts cannot tell:**
  - `no_unasked_exclusions` reads only the arguments of the two search tools, and trusts the
    case files: it takes "the reader stated nothing to avoid" to mean "no `exclude_expected`
    yet". An agent can send an exclusion for a reason it cannot tell from a fault, so its
    pass rate on the older cases means nothing on its own; the paired difference between the
    two sides is what counts.
  - `reader_profile_read` is 0 on the baseline side by construction (the Analyst does not
    hold the tool), so the difference on that row is not evidence; only the level on the
    candidate side says something. It counts steps, not Analyst runs.
  - `analyst_consulted` counts an answer received, not an answer used. That the error result
    is what a trace records for a schema failure is read from `agents/services.py`, not from
    a recorded trace.
  - `styles_to_search` counts any style target: one the reader asked for in the message, or
    free text the Analyst made up, counts the same as a tag from the profile. It is a rough
    hint that styles are in play. It counts the Librarian's own candidate searches only.
- **The stray-switch refusal is not complete.** It checks the process environment at the
  moment `run` starts. Started as `librarian-eval`, the command loads `.env` first, so a
  switch left in `.env` is seen and the run is refused. Called from Python as `main([...])`
  it does not load `.env` before the refusal, so a switch that reaches the environment later
  (from `.env`, loaded by app code) would be recorded as `env.CHAT_READER_PROFILE` but not
  refused. This was already so for the other three switches (ADR-106). The gap ADR-106 named
  is therefore narrowed, not closed: start both runs as `uv run librarian-eval`, and check
  that the baseline run recorded `env.CHAT_READER_PROFILE` as `(unset)`.
- **The first baseline cannot be reused.** The case set and the template's readers both
  change, and `compare` refuses sides that differ in either. Both sides of the reader-profile
  comparison run fresh, from one clean commit.
- **Before any run, the template needs the new readers.** `librarian-eval readers seed` adds
  the eight personas to the local template, and `librarian-eval readers holdout --readers
  book_club_romantasy,book_club_sff,book_club_rare_kind` makes those readers' hold-out variants. Neither was run for this change.
  Seeding is the first real check that every named book is in the snapshot: a seed allows up
  to 5% of a history to be missing, so a book an earlier persona names is likely, not
  certain, to resolve.
- **Older runs need a flag to be judged or labelled again, and the flag then stops meaning
  anything for them.** Adding persona files changes `personas_sha256` (it covers every
  persona file), so `judge` and `label` refuse a pass in which a rubric that needs the
  reader's profile (`customized`) would cover a persona's case from a run made before this
  change, unless `--allow-changed-personas` is given. The six earlier persona files are
  unchanged byte for byte, so the flag is safe for those runs today. But from now on it is
  always needed for them, so it no longer tells a real edit of one of those six files from
  the mere arrival of new ones: anyone who edits an older persona must check by hand which
  older runs it touches.
- **`readers preflight` has limits of its own.** The template is not migrated to the tree's
  head as a run database is, so a tool that needs a newer column can fail there and work in a
  run. It groups books by rating, not by kind, so "the 28 romantasy books" are seen as the 24
  rated low plus four listed singly. It does not look at style fragments.
- **Two of the five "must not get worse" habits were already present.** `commute_listener`
  and `cradle_midseries` use only three to five stars, and `cradle_midseries` has 12 books.
  The design lists a reader of each kind, so both were added anyway; either could be dropped
  to save about $0.15 of estimate per run.
- **Cost by the suite's own estimate:** $8.51 a side, $17.01 for both sides, and $0.34 a side
  for the first look at the seven `rated_low` cases. The $15 comparison budget is applied in
  code to each run, not to the sum of a comparison's runs (ADR-095), so nothing refuses this;
  the sum of the estimates is $2.01 over that figure. The estimate is deliberately high: the
  first baseline estimated $6.32 and cost $2.97. At that run's $0.0165 per message step, 76
  steps and 3 repeats come to about $3.76 a side.
- The `customized` judge is still unchecked (ADR-106), so its row in this comparison is a
  hint only, as the design's pass mark already says.
- Executed locally, with no database and no model: the unit tests of the settings, the
  refusal, the candidate configuration, the four scorers (also on the recorded trace of one
  real turn of today's mesh), the shape of each new persona read through
  `reader_profile/ranking.py`, the shipped cases, and `readers preflight` with its database
  steps replaced; `librarian-eval cases check`, which printed 56 cases, 70 message steps and
  the hash above; and the estimate, computed by `config.estimate_usd` without starting a run.
  Executed in CI only: the statements `readers preflight` runs and its read-only sessions
  (`test_reader_profile_db.py`). Not executed anywhere: `readers preflight` as a command on a
  template, seeding, the hold-out variant, any run, any judge pass.
- The second reader and the $9 cap (2026-12-26): the persona, case and configuration tests ran
  red first (11 failures), then green; `librarian-eval cases check` printed 59 cases, 73
  message steps and the hash above; the estimates are `config.estimate_usd`'s.
- Steps 1 to 5 of the checklist, run on the local template on 2026-12-26: `readers seed`
  resolved every book of the seven personas (none missing); `readers holdout` held out 10
  works for each of the two readers; `readers preflight` printed no `PROBLEM` line for either
  reader or variant, and the trope fragments were corrected from it (above). After the
  rebuild of `book_club_sff` its template rows and hold-out variant were deleted from the
  local template and made again (33 reads left in the new variant); the first reader's
  variant was kept, since a variant is never re-rolled. `book_club_rare_kind` was seeded
  (48 books, none missing) and given its variant (10 held out, 38 left). Preflight on all
  three: no `PROBLEM` line; each check fails all 24 low-rated books and no liked book.
- **The comparison `reader-profile-1` (2026-12-26), from commit `5f94d53`, 62 cases, 3 repeats a
  side, MLflow experiment `librarian-eval` (id 35).** Base runs
  `de6d90befb994f248247739c3db72ff8`, `48fa4a9e0c6c4d59b1593fb0315a55f6`,
  `1dfe87e4b5bd42ca84c66997979226ea` ($2.91); candidate runs `863111ac5e684026b42e1b8f5bef529c`,
  `a882ce6022e4419095a64d5c07cd7347`, `f960dfc905ad4398b853ebb62257249a` ($3.00). No errored
  step on either side (228 each); `git_dirty` False; `env.CHAT_READER_PROFILE` `(unset)` on the
  base, `on` on the candidate. The judge pass (978 calls, the owner's subscription) cost no
  dollars by the ledger.
  - `constraints_in_picks` (14 cases): 54.8% to 71.4%, +16.7 pts, interval [-0.0, +35.7]:
    **within noise** by the suite's reading, at the edge. By reader over the three repeats:
    `book_club_romantasy` 12 of 12 on the base and 11 of 12 on the candidate (the one failure
    is a science fiction novel stored with a Romance genre, not the kind the reader rated
    low); `book_club_sff` 0 of 9 on the base and 7 of 9 on the candidate (two failures: an
    urban fantasy novel, and a pick of two thrillers stored with Science Fiction or Fantasy
    genres, which is the check's error); `book_club_rare_kind` 0 of 9 on both sides, as
    expected. The first reader showed no fault on the base side in this run, so only the
    second reader carried a difference.
  - Nothing measured read worse beyond noise. `no_unasked_exclusions` read better (92.2% to
    95.3%, [+0.8, +6.2]). Within noise: `pick_count` 90.0% to 86.7%, `constraints_to_search`
    88.9% to 83.3% (6 cases), `includes_new` 100% to 98.7%, `why_grounded` 77.0% to 83.3%, the
    hold-out rows (in candidates 16.7% to 20.8%, presented 8.3% both, closeness 0.109 to
    0.119), `judge.customized` 39.3% to 44.9% (judge unchecked, a hint only),
    `judge.meets_case_note` 77.8% to 66.7% (9 cases), cost per step $0.0126 to $0.0129,
    seconds per step 9.4 to 9.8. Persona overlap 0.009 to 0.010.
  - Counts: `reader_profile_read` 0.000 to 1.000; `analyst_consulted` 0.973 to 0.967;
    `styles_to_search` 0.207 to 0.171.
  - Against the pass mark: (1) the fault is fixed for `book_club_sff` but the row reads
    within noise, so pass mark 1 is not met in the suite's own terms. It could not have been
    met in this run: only the three `book_club_sff` cases of the 14 could show this gain, and
    `compare.paired_difference` on three cases going from 0 to 1 with nothing else moving
    gives an interval that starts at 0.0 (within noise; four such cases read better). This was
    seen after the run. A later comparison needs at least four cases that fail on the base
    side; the `rare_kind` cases sit in the same row and cannot move. (2) Nothing else got
    worse beyond noise; (3) the `customized` judge is unchecked. The real readers' cases are
    counted only: across all checks, three case-checks became failing and three became passing.
- **The owner's decision (2026-12-27): switch it on for readers,** knowing that pass mark 1 is not
  met. The one made-up reader who could show the gain showed a large one, and nothing else read
  worse beyond noise. `deploy.yml` takes `CHAT_READER_PROFILE` from the repo Variable of that name
  and deploys `off` when it is unset. A setting made on the service by hand would be lost at the
  next deploy, because `--set-env-vars` replaces the whole set. The switch stays in the code until
  genre search (ADR-112) is settled, so this departs from the design's rollout step 6, which would
  have made the new text the default and removed the switch.
- **Named limit: a liked kind that is rare in the catalog cannot be reached.** The candidate
  search is led by tropes, and tropes cross genres. The snapshot holds about 48 history works
  with no fantasy or science fiction genre against about 598 science fiction and fantasy
  works. On the first look (runs `1d62ca8f92e045d1abfbbb07149204f8` and
  `9f3b0e5b4e88470b9caa406b9d1997a1`, 2026-12-26) the first `book_club_sff`, who liked
  narrative history, failed all three of its cases on both sides: with the profile, the
  Analyst targeted the tropes of the liked history books, and the search still returned
  science fiction and fantasy, because the same tropes sit on far more books of that kind. So
  when the kind a reader likes is rare in the catalog, the reader profile cannot fix the
  picks; only a search that can target genres (or a work representation that carries them)
  could. The reader was rebuilt on a liked kind the catalog holds plenty of; this limit
  stays for any real reader whose liked kind is rare.
- **Named limit: the switched-off list does not lead with the low-rated kind for either
  reader as first built**, so the fault on the baseline side is weaker than the design
  assumed. For `book_club_romantasy`, `get_user_trope_preferences` mixes romance and mystery
  tropes from the first place down; for the history-liking `book_club_sff` its first places
  were history tropes (First Contact 16th of 20). For the rebuilt `book_club_sff` it does lead
  with science fiction tropes (First Contact 7th, the first places from the science fiction
  books). The switched-on profile lists each reader's liked kind with `liked` above `rated
  low`, and the low-rated kind's entries with `rated low` at about half their books or more.

### ADR-109: A work holding another book's details is rebuilt from a fresh scout under its own Author credits, through a reviewed report; contributors are never changed by it (2026-12-25)

Numbering: ADR-107 is the highest on main; open PR #324 holds ADR-108. Renumber if another
PR lands first.

**Context:**
- GH #230 (wider fault: works whose stored details came from the wrong record). Seventeen
  works were found to be two books under one title: the right title, a reader's author, and
  the year, description, genres, moods, ISBN and page count of a same-titled book by
  someone else, and so presumably its tropes and style tags. The author-credit repair
  (ADR-082) removes the wrong Author link from each; the details stay.
- Nothing refreshes an existing work: `two_phase.enrich_fast` returns when the lookup finds
  the work; tropes are only added; a deep pass is queued only for a work the app just
  created (and `--requeue-unenriched` sweeps every unenriched work, unpaced); the edition
  fill only fills, and never replaces a stored date.

**Decision:**
- `etl/work_rebuild.py` (`scripts/rebuild_work_details.py`), plan, report, apply, in the
  series links backfill's shape (ADR-105): the operator names works by id; the dry run asks
  Hardcover, Google Books and Open Library (the fast pass's catalog sources, never a model)
  one at a time under each Author credit as stored (at most three, name order), keeps each
  answer in a local checkpoint, paces Hardcover at 3 s (at least 2: 20 to 30 of the key's
  60 a minute, which production shares), and writes a JSON report whose
  recorded answers and tagged tokens are hashed together. `--apply --report <r>
  --expect-report-sha256 <sha>` re-plans from the recorded answers, makes no request, and
  refuses on any drift (advisory lock namespace 230; `work_contributors`, `work_tropes`,
  `editions`, `edition_narrators` locked against writers).
- **The safeguard**: a work is planned only when a source's record passes the wrong-book
  guard AND lists the credit it was asked under (`ScoutManager.supporting`), Hardcover is
  among those sources, every source answered, and the fresh record (the app's own
  `ScoutManager.merge` of only the records behind the chosen credit, run offline on the
  recorded answers) has a description and at least one genre (else `thin_record`, saying
  which failed). A work with a twin (another work with exactly its title and a contributor
  named exactly as one of its Author credits, which is how the deep pass's write finds its
  work) or named in `detected_duplicates` is left alone in a class of its own. Otherwise
  "left as it is", by class.
- **What was read is what is applied**: the apply renders the report's reviewed sections from
  its own plan and refuses unless the file holds exactly them; the recorded answers stay the
  trusted input, pinned by the SHA-256 the dry run printed.
- **The apply**, per rebuilt work: year, description, genres and moods become the fresh
  record's; `deep_enriched_at` NULL; trope links deleted; the work's and its editions'
  style rows deleted through the style service and its authors' blends recomputed; each
  edition's ISBN, page count, length and date cleared and its narrator links deleted, the
  rows kept. Everything deleted or overwritten is archived in the report.
- **`--queue`**, a third step with the same report and SHA-256: one edition fill per cleared
  edition still empty (every 30 s), then from 10 minutes after the last fill one deep pass
  per work with no deep-pass stamp and no real trope link (every 60 s), through the app's
  enqueue and Cloud Tasks settings. A change to the details after the apply is noted, not a
  reason to hold the tasks back. Fills first, so an audiobook's narrators come from the catalog
  before the deep pass's model is asked.

**Decisions taken for the owner (the conservative option; alternatives named):**
- **Contributors are never changed by the apply**; differences are report-only, with the
  author-credit repair's `--remove-links` line. Alternative: remove stored non-Author links
  the fresh record does not list and add the record's missing contributors. Rejected here:
  a contributor change also touches author rows, their style rows and blends, which that
  repair already handles under its own review.
- **A line of the works file names no author.** Alternative: `<work_id> <author>` to scout
  under. Rejected: it would judge "the right book" against the operator's string rather than
  the catalog's credit; a wrong credit is corrected first, visibly.
- **A field the fresh record lacks is cleared**, and listed under `cleared`. Alternative:
  keep the stored value. Rejected: the stored value is the other book's.
- **A work whose stored details already equal the fresh record is left alone**
  (`already_matches`); any difference in the four fields is a rebuild. Alternative: rebuild
  every found work (tropes and style re-scouted anyway), or require a large difference.
  The operator drops a line to skip a work that differs only slightly.
- **Series links are kept** and listed (`series_links_kept`) for the series links
  backfill's corrections. Alternative: delete them with the details.
- **Work and edition style notes are deleted and re-scouted**, never kept, even where one
  may already describe the right book. Alternative: keep a style note the operator marks as
  right. A deleted note is in the archive.
- **Only the fresh record's records behind the chosen credit are merged**, stricter than the
  app's merge (which also takes a record that lists nobody). Alternative: the app's merge
  unchanged.
- **A rebuild needs Hardcover behind the credit, a description and a genre** (review of PR
  #328: Open Library alone with a year would have wiped a work). Alternative: any found record
  with one field.
- **A work that is probably already the right book is still rebuilt, but marked and listed**
  (same year; 80% of the shorter description's words in the other). Alternative: skip it
  silently. The operator drops its line.
- **An edition with no format is not cleared** (no fill can refill it). Alternative: clear it
  and leave it empty.
- **A record that looks like another edition is left alone** (`possible_other_edition`;
  second review of PR #328, after another tool matched a novel to its graphic-novel
  adaptation): a creative role the work lacks (adapter, illustrator, artist, penciller, inker,
  colourist, letterer; not translator, editor, narrator or cover artist, which the novel's
  own editions carry; not a role the work already has, since the owner repaired those links),
  a comics genre on the fresh record whatever the stored genres say (they are the suspect
  details: a novel stored with its adaptation's details already carries "Comics"), or Hardcover's and Open Library's
  first-publication years more than 2 apart (Google Books' date is a volume's). A works-file
  flag, `accept-other-edition`, states that the work is that edition; it is hashed with the
  inputs. Alternative: plan it and rely on the reviewer. It cannot see an abridgement or a
  foreign edition with the same roles and genres.
- **The thin gate reads Hardcover's own record**: it must supply a real description (40
  characters and 6 words, no placeholder phrase), and one genre must be more than a broad
  label (`tag_maps.CONDITIONAL_DROP` plus this tool's short list). Alternative: judge the
  merged record, which Google Books alone could fill.
- **A refusal of the reviewed sections names the work and field paths**, and the runbook lists
  the harmless database changes that cause one; a new dry run from the checkpoint is free.
- **`--queue` re-checks twins and `detected_duplicates` before each deep pass** and skips a
  rebuilt work that is gone. A twin made after the queue step is still not seen.

**Alternatives considered:**
- Re-running `enrich_fast` for the work -> it returns at the lookup; changing it would change
  every reader's add path.
- Leaving the queueing to `--requeue-unenriched` and the edition sweep -> the first queues
  the whole catalog's unenriched works at once with no report; the second plans only
  reader-chosen editions. Kept as backstops in the runbook.
- Deleting and re-creating the works -> reading history, To Read, suggestions and import rows
  point at the work and edition ids.

**Consequences / residuals:**
- Between the apply and the deep pass a rebuilt work has no tropes; a reader's profile and
  the Librarian's picks see it without them. About 45 minutes for 17 works with two editions
  each at the defaults (arithmetic); a deep pass that finds nothing is retried for hours,
  then given up and left to `--requeue-unenriched`; one over budget waits for the next UTC
  day.
- Cost (arithmetic): expected about $0.70 to $2.40 for 17 works; worst about $3 to $6 (an
  empty deep pass runs up to nine times, each paid; `work.editions[0]` is unordered, so an
  audiobook edition can add a model call each run; narrator rows the fills create become
  style-scout subjects). A second `--queue` before the tasks ran doubles it.
- Not made right: pitch text (`suggestions.justification`, `because_tropes`) about the other
  book; tropes derive from title and author only; a style scout in flight that read the old
  details can store after the apply and is then skipped by the re-scout; the queue audience
  is not checked against the service's (GH #313); a Google Books 200 reply that is not JSON
  reads as "no record".
- The guard's own residual: two books with one title by authors of the same name pass it.
  The report's side-by-side is the check.
- A source that answers "no record" for a book it has makes the fresh record thinner; a
  failed request is never read as "no record" (the work is `source_failed`).
- The deep pass asks under the first Author credit the database returns, and for an
  audiobook replaces the fill's length with its model's when it gives one (the app's
  behaviour, GH #304).
- **Not rehearsed**: unit tests executed; the Postgres round trip runs only in CI; nothing
  has been run against a live source, a catalog copy, prod or the queue
  (`docs/runbooks/work-rebuild-230.md`).

### ADR-110: The owner's series rulings and series merges go in the backfill's corrections file and through its gate; four columns on `series` keep them (2026-12-25)

Numbering: ADR-109 is the highest on main when written (PR #328); open PRs hold ADR-108.

**Context:**
- GH #300, slice 1. Design: `docs/superpowers/specs/2026-12-23-series-and-position-design.md`
  ("What merging two series costs", "The operator's file"). The links backfill ran on prod on
  2026-12-25 (441 series rows, 1,014 links). Its corrections file could set or remove one
  link, never create, name, merge or dismiss a series row.
- The owner's cases from the backfill's review: books whose sources did not agree and have no
  row ("no_two_agree"); a series the label and Hardcover name differently; one series stored
  twice (a label's own "Sinners" beside Hardcover's "Sinners Duet"; Hardcover's two "The Condor
  Trilogy" rows and two "The Fallen" rows); rows that are not series for this catalog
  (imprints such as "BookShots", lists, adaptations, typo rows, alternate orderings).
- The owner's review (2026-12-25) also ruled out joining names that differ by a trailing Duet,
  Duology, Trilogy, Saga or Series globally: of four groups it would join, one was wanted,
  one an exact duplicate, one an umbrella and its arc ("Red Rising Saga" / "Red Rising"), one
  two authors' series. Umbrellas and arcs are common in Hardcover (140 prod works in more than
  one series) and must never be merged or offered for merging.
- An independent review of PR #329 found the combinations wrong (a report that said "held
  back" where the apply wrote; a crash on `link` + `merge` of one row; standing lines that
  moved to a merge's survivor; a merge line that refused once applied) and a dismissal that
  reached too far (by folded key, across authors, over Hardcover rows and over the owner's own
  `link`). The decisions below are as fixed.
- A second independent review found: a held-back answer that depended on the order of a
  book's series (the writer asked about rows it had planned a moment earlier); two lines for
  one link, one through a merged row, that never settled; a `name hardcover:X` that changed
  meaning once an id-less survivor took X as its own; a `link` + `merge` + `not_a_series`
  file that applied and then refused forever; a token that missed a row's merged ids; a live
  read that never loaded the operator's row, so its stand-in could not fire. Fixed as below.

**Decision:**
- **One file, one gate.** The rulings are lines of the existing corrections file
  (`etl/series_backfill.py`; `--corrections`, `--corrections-only`), recorded in the report's
  hashed inputs (report format 2) and applied by the same SHA-256-pinned apply under the
  tool's lock and the table lock, one statement a row, each refused unless it changes exactly
  that row; the tokens carry every row and link as reviewed (a ruling's row in full,
  `row_state`: names, keys, merged Hardcover ids and row ids, the owner's marks), so drift
  refuses. A series is
  named by row id or `hardcover:<id>`. Kinds, planned in this order after the corrections and
  before any source's link: `restore`, `link`, `name`, `merge`, `not_a_series`. The file is
  checked before any source is asked by planning it as the run will (`check_operator_file`).
- **The file is kept and passed every time.** Once applied, the same file is never refused,
  plans zero operations and changes nothing on every later run, FOR THE SHAPES
  `test_series_rulings_settle.py` GENERATES (1,009 scenarios; CI also checks that the real
  apply on Postgres leaves exactly the catalog the plan's in-memory `after` promises,
  `test_series_rulings_db.py`). The shapes: each line kind (`set` on the book in the merge or
  on another book, `remove`, `link`, `name`, `not_a_series`, `restore`) naming the row merged
  away OR the row kept, by row id and by Hardcover id; either row with or without a Hardcover
  id; the book in the kept row at the same place, another place or not at all, and in a third
  row besides; with and without a recorded Hardcover answer filing it under the merged id;
  the other book by the same or another author; the merge line added with the other line, after
  it, or before it. Also: `remove W A` + `remove W B` + `merge A into B` (one file, or after the
  first removal); chains of two and three merges, in order or in reverse, in one file or one
  run each, with a `link` through the first merged id; remove + merge + name, and link + merge
  + set on another book. Not generated: more than one merge into one row at once beside other
  kinds, merges across authors' books, and the residuals below. A merge records the merged row's id (`merged_series_ids`)
  beside its Hardcover ids (`alias_hardcover_ids`, which keeps the id a survivor with none took
  as its own), and "through a merged id" is read from that record, never from which id the row
  carries now. **The one rule for a line that names a merged-away row**, per kind:
  - `merge`: when both its rows already were one live row before this run, it is in force
    (`merge_in_force`; so are both lines of a chain "A into B", "B into C" once applied); a new
    line naming the row to keep through a merged id while the other row is still its own is
    refused, and so are two lines of one file that fold rows into each other. Merge lines are
    planned in the order a chain needs (`_merge_order`), whatever their order in the file.
  - `link`: goes to the surviving row (`via_merged_id`, and a note in the report).
  - `set`: acts on the surviving row (`via_merged_row`).
  - `remove`: plans nothing and holds nothing back (`superseded_by_merge`): "not in A" says
    nothing about the survivor, and followed there it deleted the book's right link to the
    survivor on the run after the merge and kept the sources from writing it again (the third
    review). In the run that applies the merge, a removal of the merged row holds nothing back
    from the links plan either, so that run plans what the next one will. Because it holds
    nothing back, a links run may put the book back in the kept row through the merged
    Hardcover id or name: the dry run says so on that link, under
    `report_only.relinked_after_merge` and on the removal's own entry, naming the `remove` line
    and the id the link arrived by, and the superseded entry says how to keep the book out
    (`remove <work> <kept row>`, which may stand in the same file as the merge: a removal of a
    row the file merges away is no second word in the duplicate check).
  - A line naming the row KEPT is planned as on any live row; a `remove` of a work from the
    kept row wins over the same file's merge: the merged row's link of that work is dropped,
    not moved in (`merge_drop_link` with `removed_by_file`, `dropped_by` in the report).
  - `name`, `not_a_series`, `restore`: plan nothing (`superseded_by_merge`: they were about
    another row; the owner names the survivor by its own id if he means it).
  Two lines about one work's link to one row (`set`, `remove`, `link`) refuse the file, even
  when they agree, compared by the row each reaches once the file's merges are planned
  (`_one_line_per_link`); the error names both lines. Merge lines that lead back to where they
  started refuse the file.
- **`link <work> <hardcover:ID|-> <place> <name>`** writes an operator's link, creating the row
  (marked as the owner's name, id a UUIDv5 of work and key) when none exists. Refused only
  when the row it resolves to is dismissed. The STORED operator's link stands in for the
  work's label of the same series (the same key, or the same but for a trailing kind word):
  that label writes nothing, in the backfill and in the live writer
  (`service.stood_in_by_operator`); a label of another series is linked as always. The live
  writer's read (`service.load_catalog`) loads, beside the rows found by Hardcover id, key or
  alias, the rows of the work's own operator links: a label "Ember Vow" has another key than
  "Ember Vow Duet" (the key keeps "Duet"), and without that row the stand-in could not fire.
- **`name <series> <name>`**: name and key become the owner's, the old key an alias, the
  Hardcover id stays; `owner_named_at` makes a later adoption keep the name. Refused when
  another row of the same author already answers to the new key (merge instead).
- **`merge <A> into <B>`**: every link moves (one kept where a work is in both at one place,
  by `series_link_merge.merge_operation`); A's keys, Hardcover ids and row ids become B's
  (A's Hardcover id B's own when B has none, still listed in B's `alias_hardcover_ids`); A
  is deleted. Not planned (`merges_blocked`) when
  a work is at different places in the two, when both rows carry Hardcover ids and share a
  work (an umbrella and its arc), or when a row is dismissed. No override.
- **`not_a_series <series>`** deletes every link to the row (listed in full for an undo) and
  keeps the row, marked. What it holds back from then on, exactly (`service.ruled_out_row`):
  a link carrying a Hardcover id the row holds (its own or merged); a dismissed row WITH a
  Hardcover id holds back nothing by name; a dismissed row with NO Hardcover id holds back a
  link whose name is its name, compared as written with case and spacing ignored
  (`service.same_plain_name`, never the folded key), from any author's book, unless the link
  would be written to a live row of that book's author answering to its key: for a label link
  any such row (R2), for a Hardcover link only one with no Hardcover id, which it adopts (R4).
  A live row with a Hardcover id of its own is not where a link of another id goes, so it
  lets nothing through (else storing "The Foo" (556) let "Foo" (555) past a dismissed "Foo" on
  the next run). Asked of the rows as loaded, never of rows the same call planned, so the
  backfill's report and its operations agree (one order-dependence is left; see residuals). It never blocks a `link` ruling to another row nor Hardcover adopting a live row. The report says it per row in one sentence
  (`holds_back`) and lists the rows sharing its key or name (`related_rows`). `restore` clears
  the mark; the links come back from the sources at the next dry run. A file that links a work
  to a row and dismisses it refuses, also when it links to a row the same file merges into
  the dismissed one.
- **The live writer** finds a row by a merged Hardcover id, applies the same `ruled_out_row`
  and stand-in rules, keeps an owner's name on adoption, and, once its writes hold the tables
  (`LOCK TABLE series, work_series IN ROW EXCLUSIVE MODE`, within its 3-second bound), asks
  again which target rows are dismissed and drops their links: a dismissal applied while it
  waited (the review's race). A write that plans nothing takes no table lock and waits for
  nothing. The fast pass never re-writes series for a work it finds
  existing; persist can, when its own duplicate re-check resolves an existing work, and then
  the same rules apply.
- **Migration `f2a3b4c5d6e7`** (additive, four columns on `series`):
  `alias_hardcover_ids integer[] NOT NULL DEFAULT '{}'`, `owner_named_at`, `not_a_series_at`
  (timestamptz, NULL = no ruling), `merged_series_ids uuid[] NOT NULL DEFAULT '{}'`. Migrate
  before merge (ADR-058). Rule 11: the works merge reads none of them (runs before and after);
  the write path stores a book without its series, with a warning, without them; the backfill
  refuses without them. Tested by downgrading to `e1f2a3b4c5d6`. `etl/work_rebuild.py` (PR
  #328) counts `work_series` rows with explicit columns and is unaffected.
- **Report-only lists** for the rulings, nothing planned from them: `merge_candidates`
  (`same_name`: one key and an author in common, unless both rows carry Hardcover ids and
  share a work; `name_with_kind_word`: a row Hardcover does not know whose key equals another
  row's of the same author once a trailing duet/duology/trilogy/quartet/saga/series is
  dropped; never across authors) and `dismissal_candidates` (`no_position`, `alternate_order`
  when the name says so and another row holds more than half of its works, `no_work`). Each
  listed row carries its id, name, Hardcover id, Author credits, number of works and the rows it
  shares works with, and each entry the exact line to rule it. The owner's rulings of
  2026-12-25 these serve: duplicates are merged; edition, adaptation and alternate-order rows
  are dismissed, keeping the plain row; an alternate-order row with no plain counterpart is
  kept and renamed; umbrellas and their arcs stay.
- Rows with no work are never deleted by the tool (only a merge deletes a row); they are listed.
- **The narrow kind-word rule (the owner, 2026-12-25).** In `series/compare.find_disputes`, so
  the live write path and the backfill share it: a book's own label entry and one of
  Hardcover's links for THAT book agree when their keys differ only by one trailing Duet,
  Duology, Trilogy, Quartet, Saga or Series (`names.AGREEING_KIND_WORDS`) AND the place is
  EQUAL. What it changes: it is asked only when the keys differ, and the key already drops a
  trailing Series, Saga, Trilogy, Duology or Quartet, so in practice it adds "Duet" and stacked
  words ("Saga Series"), at equal positions only (a label's "#0" against Hardcover's 0.5 stays
  a dispute; so does a Hardcover link with no position). Pairs whose keys match keep the old
  rule, so no pair that agreed before now disagrees. Hardcover's link is stored under
  Hardcover's name; nothing else uses the rule.

**Alternatives considered:**
- A second tool for rulings: rejected; the corrections file and gate already do exactly this
  review, and one file keeps one record of the owner's word.
- Keeping merged ids by leaving the merged row as a pointer: rejected; it needs columns all
  the same and leaves a row that is not a series.
- A dismissal by folded key or for every name of a Hardcover row (the first version): too far
  reaching (the review's probes held back a live "Condor" and another author's "Condor Series").
- Keeping a dismissed row's links and filtering every reader: rejected; the works merge and
  every later slice would each need the filter.
- A `take hardcover` / `take label` ruling (the design's wording): not built; a `link` line
  gives the links themselves.

**Residuals:**
- After a dismissal of a Hardcover row, a label of its name makes an id-less row of its own
  (listed as `series_created` and, if it holds no position, as a dismissal candidate); the
  owner dismisses that row by name if he wants the label held back too.
- A dismissal of an id-less row holds back its exact name for every author without a live row
  of that name, a legitimate other series of that exact name included (listed under
  `held_back_not_a_series`).
- A merge carries no order decision (nothing writes one yet) and not the merged row's
  `main_books_count`.
- `compare.find_disputes` compares a label with Hardcover by key, not a row's aliases: after a
  `name`, a label of the owner's name beside Hardcover's other name is still a dispute.
- The file's early check runs without the sources' answers; a line that could only fail
  against an answer would refuse after the asking (none is known).
- Two Hardcover links of one book whose keys are equal, neither id held by a row, beside one
  live id-less row of the author and a dismissed id-less row of their name: both pass the
  dismissal (the live row lets a Hardcover link through when it would adopt it); the first in
  order adopts the live row and the second creates a row of the dismissed name. Which id the
  live row takes depends on the order. Not fixed: a fix belongs in the adoption rule (R4),
  whose first-come order predates the rulings. The new row is listed under `series_created`.
- An id-less `link` line (`-`) whose row has no Hardcover id does not stand in for a Hardcover
  link of ANOTHER name for the same book ("Deadly Divine Duet" beside Hardcover's "Deadly
  Divine", 900): a links run makes a second row. A run with answers warns
  (`report_only.ruled_series_hardcover_knows`, with the `hardcover:<id>` line to write); a
  corrections-only run asks no source and cannot.
- A database merged by the code before this review's change (an adopted Hardcover id not kept
  in the survivor's `alias_hardcover_ids`) would refuse a later `merge ... hardcover:<that id>`
  line. None exists: prod has no ruling applied (`rulings in force: 0` at A3).
- A live write that read the catalog just before a merge apply committed links to the deleted
  row and fails on the foreign key inside its savepoint: the book is stored without ANY of its
  series links for that add, not only the one to the merged row (logged), and the next dry run
  links it.
- The live writer's re-check under the lock asks about the EXISTING rows it writes to. A new
  row it creates for a name that an id-less dismissal committed while it waited is created and
  linked: a live row of the dismissed name, which the owner dismisses in turn (or removes the
  link).
- A ROLLBACK of the code after rulings were applied erodes them: the old writer re-creates a
  merged row for a merged Hardcover id (two rows can then hold one Hardcover id: one as its own,
  one as an alias) and links books to dismissed rows. The runbook's rollback section says how to
  find both.
- The merge line a candidate list proposes picks a survivor by a fixed rule (Hardcover's row,
  else more works, else the lower id); the owner may write the line the other way round.
- A merge chain cannot be extended at its head once applied: after "B into C", a new "A into B"
  is refused (it names the row to keep through a merged id). The owner writes "A into C".
- A `remove` of a work from the kept row drops the merged row's link of that work whatever its
  source, also when the `remove` line is older than the merge. An operator's link is dropped too
  when the line that wrote it is no longer in the file (while it is, the file is refused for two
  lines about one link). The dry run names the `remove` line (`dropped_by`); nothing else warns.

### ADR-111: Whether a series' order matters is decided once per series by a data rule and a scout, through a reviewed report; the owner rules where they disagree (2026-12-26)

Numbering: ADR-110 is the highest on main when written (PR #329); open PR #324 holds ADR-108.

**Context:**
- GH #300, the order flag of slice 1. Design: `docs/superpowers/specs/2026-12-23-series-and-position-design.md`
  ("Whether a series' order matters", "The order report"), approved by the owner on PR #302:
  a rule from the data, a one-time question to a scout, and the owner's ruling; disagreements
  and unsure answers go to him, not to a second model. The `order_*` columns came with
  migration `e1f2a3b4c5d6` (ADR-104) and nothing wrote them: every series counted as "order
  matters", which refuses good entry points of a universe list ("Mort" in Discworld).
- The design's series-side request had not been run live. It was, on 2026-12-26, from the
  developer's host with the app's Hardcover key: 13 read-only requests, 3.6 s apart (Discworld
  1018, City Watch 11094, The Enderverse 10000, Enderverse: Publication Order 5616, The Shadow
  Series 1051, Throne of Glass 5509; by name The Realm of the Elderlings, Hercule Poirot, The
  Chronicles of Narnia; an id that does not exist; Star Wars Disney Canon Novel 6706, 129
  books; the duplicate row 9148; 132709, whose `canonical_id` points at no returned series).
  Every one answered. Hardcover's guide filters (no compilation, no merged or partial book,
  `distinct_on: position`) work as documented; each book's own `book_series` with its
  series' `primary_books_count` and `canonical` come back nested; a missing id answers an
  empty list; a duplicate row answers with `state: duplicate` and its `canonical_id`.
  Eight answers are recorded under `test/data/series_order_live/` (catalog data only). So the
  rule runs on Hardcover's list, not on the catalog's links (the design's fallback).

**Decision:**
- **The data rule** (`series/order.py`): a series' main volumes are its whole positions >= 1,
  not compilations, one book a position; a main volume sits in a smaller series when it is
  also a main volume of another series whose `primary_books_count` is known, above 0 and
  smaller than this series' own (a link to a duplicate row Hardcover marks is read as its
  canonical series, the scout's own rule); a **universe list** has at least 4 main volumes and more than half of them
  in a smaller series. Otherwise it says nothing, and it says nothing for a series with no
  Hardcover id, one Hardcover marks a duplicate, or one without a main-book count. Live:
  Discworld 40 of 41, The Enderverse 15 of 15, Enderverse: Publication Order 15 of 17 (both
  lists come out as universe lists, the design's "one universe, two lists"), City Watch 0 of 8,
  Hercule Poirot 13 of 45 (nothing), and The Realm of the Elderlings 16 of 16: the design's
  named blind spot (an umbrella of trilogies read in order), caught only when the scout says
  "matters". Unit tests pin both numbers. The spec's named blind spot "two numberings of the
  same books" stays one: a near-duplicate list, or a duplicate row Hardcover has not marked,
  with fewer main books counts as a smaller series (a test asserts it). A guard against it was
  tried in review and removed: it departed from the approved rule (a five-book list opened by a
  trilogy said nothing where the rule says universe list). Its checks are the scout's answer and
  the report's `shared_books` list.
- **The scout** (`scouts/series_order_scout.py`): the grounded model through `generate_json`
  with an enforced answer shape on Gemini (refused elsewhere unless `--allow-prompt-json-scout`) (`SeriesOrderAnswer`: matters / does_not_matter / unsure and a
  reason), a search offered not required, prompt file `scouts/prompt_files/series_order.md`
  version 1 (golden digests pinned). It is shown the series' name, its Author credits and the
  titles and positions known (Hardcover's list when it answered, else the catalog's links), and
  never the rule's verdict: `ask` takes none and a test asserts the prompt's words. An answer
  outside the shape, an empty or multi-line reason, or a refused schema is no valid answer.
  The provider ENFORCES the shape only on Gemini: `ClaudeGroundedLLM.generate_json` asks for
  JSON in the prompt and validates afterwards. So the tool refuses to ask under a backend that
  does not enforce it unless `--allow-prompt-json-scout` is given; every answer records the
  backend and the model that answered; and the checkpoint's question key includes the backend
  and the prompt's version, so no answer is reused across backends or prompt versions. Names
  and titles go into the prompt on one line each (whitespace collapsed).
- **The table** (`order.decide`), exactly the design's: universe + does not matter → off by
  `data`; universe + matters → both answers kept, nobody decides, listed (`data_and_scout_disagree`);
  nothing + does not matter → off by `scout`; nothing + matters → on by `scout`; unsure → kept,
  listed (`scout_unsure`); no valid answer → nothing stored, asked again.
- **One writer** (`series/order.py`, the trope vocabulary's pattern): a model decision (`data`,
  `scout`) only on a row nobody decided and not ruled out, enforced in the UPDATE's WHERE; the
  owner on any row, naming the decider he replaces; `clear` ("undo this decision and decide it
  afresh") puts a row back as a new row starts and stamps `order_evidence` with the time of the
  clear. Every checkpoint line and recorded answer carries the clear stamp it was asked under,
  and answers kept from before a clear are neither reused nor planned (they are `stale`), so the
  next run asks both deciders again and pays for it. `order_evidence` keeps what each decider last said (`data`, `scout`,
  `owner`), also when nothing was decided, so a series is not asked twice and an owner's ruling
  does not erase the scout's answer. A unit test greps `src/` for any other writer.
- **The order report** (`etl/series_order.py`, `scripts/decide_series_order.py`), the house
  gate: a READ ONLY dry run with no session open while it asks; one Hardcover request and one
  question (up to two billed calls) a series nobody decided that holds a work (not ruled out,
  answers not kept; a series with no work is listed, `no_works_not_asked`, and not asked);
  every answer appended to a local checkpoint (the links backfill's `Checkpoint` file
  handling, subclassed; its `_Paced` wrapper with a judge for the series answer), reused while
  the Hardcover id, the question key and the clear stamp are the same, so a stopped run or the
  full run after the trial pays only for what is missing; the operations `set_order` and `keep_answers` (and `clear_order` for the
  owner), one tagged token a series carrying the row as reviewed and a hash of the evidence;
  the apply under advisory lock class 302, then `series` in ROW EXCLUSIVE mode, then the named
  rows in id order FOR NO KEY UPDATE (FOR UPDATE, as first built, blocked the foreign-key check
  of every live link insert into a named series, so a book added during the apply lost its
  links after 3 s; the table lock first makes the links and rulings apply, which takes SHARE ROW
  EXCLUSIVE as its first lock, wait rather than deadlock), a re-plan from the recorded answers,
  refusal on any difference, every write changing exactly its row, and no outside call.
  `--settle-check --report <r>` re-plans a report's recorded inputs against the database, asks
  nothing and writes nothing: 0 operations once it is applied. The owner's rulings (`--set-order <series> on|off|clear "<reason>"`, or
  `--rulings <file>`) go through the same plan and apply; `--rulings-only` asks nothing.
- **The lists** the design names: for the owner's ruling (both answers, the line to rule
  with), every series planned "order does not matter" with who and why, a sample of 20 the
  scout marked "order matters" (by a hash of the id, so the same 20 for the same answers),
  no valid answer, pairs of series where more than half of each one's catalog works are in
  both, and the measures (each way, disagreements, unsure, owner reversals in force).
- **Trial and cost.** `--limit N` asks the first N series in id order among those that still
  need asking (`--only`/`--only-file` name series); after an apply the same `--limit` names the
  next N, so the free re-check is `--settle-check`, never a second `--limit` dry run (the first
  runbook said otherwise; it was wrong and paid). Before its first request a run prints the
  series it will ask, the Hardcover requests, the questions and the worst-case billed calls.
  `--max-model-calls` bounds BILLED calls as the usage rows count them (`generate_json` asks
  once more after an empty or invalid reply), budgeting two a question. Each scout reply keeps
  the usage it was paid with (`capture_usage` per question: calls and tokens a model; an
  operator run has no signed-in user to write usage rows for), so the report states
  `usage_this_run`, `usage_reused_paid_earlier` and `usage_pricing_these_answers`, and a report
  built from kept answers still says what they cost. No price is assumed: the owner approves
  the full run on the trial's `usage_pricing_these_answers` scaled to the series left, with the
  two-calls-a-question worst case beside it.
- **No migration.** The columns and `ck_series_order_decided_by` already exist. A CHECK tying
  the columns together (no decider ⇒ order matters and no time) was considered and not added:
  it would need a migration and a pre-migration fixture for a rule the only writer already
  keeps; it is the first thing to add if a second writer appears.

**Alternatives considered:**
- The rule on the catalog's links (the design's fallback): not needed; the series-side
  request answered for every case tried, and the catalog holds few books of most series.
- Asking the scout with the rule's verdict, or only where the rule is silent: rejected by the
  design; the two answers must be independent to be compared, and the umbrella blind spot is
  caught only by the scout's own answer.
- A second model to rule on disagreements: the owner's call is to start with him and count.
- An append-only decision log: the design's call; the reports hold the history.

**Residuals:**
- The scout's accuracy is unmeasured until the owner reads the report's lists; for a series
  first stored by a lookup the flag is "order matters" until the next run of this tool (the
  live path is the next PR).
- The rule's blind spots (a loose series with no sub-series, sub-series Hardcover has not
  entered, an umbrella read in order, two numberings) are the design's; the scout and the
  shared-books list are the checks. The shared-books list reads the catalog's links only.
- `run.usage` is what the call reports through the metering hook; search charges are not in
  it (`run.searches` counts the searches reported).
- A series merge (ADR-110) keeps the surviving row's decision and loses the merged row's.
- Nothing refreshes a decision when Hardcover changes a list; `clear` and a new run ask again
  (and pay again).
- A merged survivor keeps its own decision. One decided while it had no Hardcover id is not
  asked again when a merge gives it one (only a row whose answers are kept undecided is).
- An adoption by the live writer of a row the apply has locked waits for the apply, at most
  3 s, then stores that book without its series links.
- Under `--allow-prompt-json-scout` the shape is validated after the fact, not enforced, and
  one question can report more than two usage messages, so billed calls can pass the
  two-a-question reservation of `--max-model-calls` and the "Before asking" maximum.
- A book add that adopts two named id-less rows, the higher id first, can deadlock with the
  apply's id-ordered row locks; Postgres aborts one (the book loses its links, or the apply
  refuses and is run again). Reasoned, not seen. How long the apply holds its locks is not
  measured.
- `--settle-check` "SETTLED" means nothing is left to apply from that report and every series
  it planned for was found as it saw them; it does not mean every series is decided.
- A checkpoint written before the question key changed (backend and prompt version) keeps its
  Hardcover answers but none of its scout answers. No paid checkpoint exists yet.
- Executed: unit tests on the host; the CLI round trip and the writer's statements in CI's
  Postgres only. Not executed: any run against prod or a copy, any real model call for this
  question.

### ADR-112: Behind `CHAT_GENRE_SEARCH`, the catalog search can be asked for genres: they move books up and remove none, and a book the search without them drops for a stated exclusion stays dropped; the switch is off by default and needs `CHAT_READER_PROFILE` (2026-12-26)

Numbering: ADR-111 is the highest on main when written; open PR #324 holds ADR-108.

**Context:**
- GH #334. The search matches tropes and styles only, and a trope that history books carry is
  carried by many novels too. On the eval's copy of the catalog, the targets of a made-up reader
  who likes history gave a pool of 30 with one history book in it, so ranking the pool afterwards
  could not help. The design (owner-approved 2026-12-26, PR #335:
  `docs/superpowers/specs/2026-12-26-genres-in-candidate-search-design.md`) holds the
  measurements and the owner's ten answers. This ADR records its slice 1 as built; slice 2, the
  Critic judging fit to the reader, is separate.
- The owner's rules: genres move books and remove none; the Analyst names no genre to avoid; the
  stored tags stay as they are; genre search takes effect only with the reader profile on.

**Decision:**
- **The switch.** `switches.genre_search_on()` is true only when `CHAT_GENRE_SEARCH` and
  `CHAT_READER_PROFILE` are both `on`. Production sets neither.
- **The search** (`mcp.server.search_catalog`). Tags are compared by `etl.genre_match.genre_key`
  (lower case, ASCII letters and digits), which exists a second time in SQL. A pre-query finds the
  works that carry an asked genre. The trope statement then reaches a wanted work by any of its
  tropes, not only the 20 nearest, and multiplies its score by `GENRE_FACTOR` (0.8); every other
  work is reached and scored as before. The style arm lifts wanted works by the same factor. The
  books the reader finished too recently to re-read (`reread_eligibility`) are held back from both
  arms: they would rise with their kind and then be dropped after the cut.
- **What an asked genre finds** (`etl.genre_match.asked_genres`).
  - It is looked for under its own key and under what `tag_maps` stores for that spelling
    ("historical fiction" is stored as "Historical"). The cleaner's guesses at messy source tags
    are not applied: they read "Fiction without romance" as Romance.
  - **The split rule.** An entry with commas or slashes is split. Each part is looked for the same
    way, and also under the whole entry, since a stored tag can hold a comma ("Gods, Greek"). A
    part that finds nothing is named as unknown.
  - Fiction, Young Adult, Adult, Juvenile Fiction and Juvenile Nonfiction sit on every kind of
    book. They are looked for only when they are all an entry says ("Young Adult", or "young adult
    fiction", which is stored as that). In "Fiction, Historical" the Fiction is passed over, and
    is not called unknown.
  - At most 20 genres are read, before the session opens. More are counted in the log.
- **A stated exclusion.** When one is given, the same search without genres is worked out as well:
  its trope statement runs beside the genre one, and its style cut is taken from the style arm's
  own ranking. Both keep the recent reads, whose places would otherwise go to books that search
  does not rank. A book that search ranks is judged on exactly the score it merges for it, so a
  book it drops stays dropped. A book that is a candidate only because of the genres is judged on
  its score without the factor: its best link among the 20 nearest tropes, or over all its tropes
  when it has none there, and its style distance.
  - **The fill rule.** The survivors of the lifted pool come first. Only where they are fewer than
    the limit do the books that search returns, less the recent reads, fill the places left, best
    first. An exclusion can fall on every book the genres brought in; this way genres never leave
    fewer books than that search returns, up to the limit and not counting recent reads.
  - The choice in it: a wanted book that is a near miss of the exclusion keeps its place although
    a book clear of the exclusion could have it. The reader asked for the genre, and a near miss is
    what the exclusion rule keeps. In the final order near misses still come last.
  - Accepted oddity, also in the design: a book that is a style candidate today can be
    dropped on that weak score, while a similar book that matches no style, so has no score today,
    is judged on its better trope link and kept. It errs on the side of what the reader asked.
- **What comes back.** With a known genre each row says `in_wanted_genres`;
  `get_recommendation_candidates` also lists `unknown_genres` when there are any. The Critic's
  direct search returns a list and does not learn of unknown genres. Genres alone do not search.
- **Who names them.** The profile lists up to 8 genres ranked and rated as tropes are, not compared
  with the catalog, in at most 2,700 characters. The Analyst answers `TargetsWithGenres`, choosing
  from a list in its prompt. The Librarian passes them on, with any the reader names, and hands
  them to the Critic.
- **The list** (`agents/genre_list.py`): genres on 5 or more works, in their commonest spelling,
  without the same five tags; the 100 on the most works, written in name order. The tags come from
  outside sources and go into an instruction, so a name is letters, digits, spaces and & ' - / . in
  at most five words and 60 characters. It guides the Analyst; the search matches any tag a book
  carries. It loads and caches as the style
  tags do, only with the switch on, and falls back to a seed of 71 names. The style tags' cache
  class became the generic `agents/loaded_cache.LoadedCache`; `ApprovedVocabularyCache` keeps its
  name, behaviour and tests.
- **Variants, not edits.** Three functions take the place of `search_internal_database`,
  `get_recommendation_candidates` and `get_reader_profile` under the same tool names, and three
  prompt files that of `analyst_profile`, `librarian` and `critic`. FastMCP does not list the
  functions, and the command-line Claude backend ignores the switch.
- **Off means unchanged, and is tested:** the two pinned declaration files and every pinned prompt
  hash are untouched; the statements of three searches and one made-up reader's profile were
  frozen from main before the change and are compared whole, except the column lists of the two
  statements that load whole rows (a migration changes those); genre search on with the profile
  off is compared with the switched-off snapshot.
- Builder's choices the design left open: a JSON text and lists in lists are read as the list they
  stand for; blank entries and entries that are no text are ignored without a word; a text over
  200 characters is no genre, and is named back cut short; an unknown genre is named even when the
  search found nothing or had no target; the style-tag and genre warm-ups of a turn wait together, so the bound
  stays 2 s; `target_genres` is each tool's last argument.

**Alternatives considered:** in the design: genres after the pool, a wider pool, a separate genre
arm, genres as a filter, a map from tags to kinds.
- Judging only the lifted pool, as first built: 35 books of a genre that all carry the excluded
  trope filled the pool of 30, were dropped, and left nothing where the search without genres
  returns ten books. Found in review of PR #336.
- Ranking the books of the search without genres against the lifted pool outright, the first fix for
  that: 25 books clear of the exclusion pushed out 35 wanted ones that were near misses, and the
  result held no book of the genre. Found in the second review.
- Sending asked genres through all of `clean_genres`: a slash keeps only the last part ("Sci-Fi/
  Fantasy" lifted Fantasy alone), and a leading "fiction" is dropped. Found in the second review.
- Judging every candidate on its own unfactored score, which the design first specified: with
  tropes and styles in one search, a genre could bring a book into the second arm at a better score
  than the one that drops it today. Found while building; the design was corrected to the rule
  above.

**Consequences / residuals (named limits):**
- Nothing changes for readers until both switches are set, and they are not to be set in production
  before the eval's comparison and the owner's go-ahead.
- **The eval does not know the switch yet** (it does since ADR-113); its PR follows #324. Until then a configuration cannot
  set it, and a run with both variables in its environment would use genre search unrecorded and
  with the seed list: the eval's opener does not load the genre list (`genre_list.load_strict()`
  is there for it, and `read_genres(session)` for the template's). `chat_prompt_versions()` lists
  the three new prompts for every run, rendered with the seed genres unless it is given others.
- **The exclusion rule is exact up to ties at the cut.** The trope statement without genres orders
  by score alone, so of several books with one score at the edge of the pool Postgres picks some.
  The copy run beside a genre search could pick others than a separate search would.
- **Found after the merge (ADR-113): in a search that also names styles, genres move no book past one
  that carries every style asked for.** The lift multiplies a book's distance, and that book is at
  distance 0, so a wanted book can tie it and never pass it. The design states the mechanism and not
  what follows from it: a kind that is rare among the books with those styles stays out. For the
  made-up reader who likes history, both recorded searches with style targets return no history book
  clear of science fiction and fantasy, with or without genres; two readers whose kinds are common do
  gain. In that replay 10 of 32 searches named styles.
  Since ADR-114 the wanted genres, taken together, get at least half of the list.
- With a wrong or noisy tag a book of another kind moves up; about half of the works tagged History
  are novels. The factor is untuned.
- With an exclusion a genre search can still return fewer books than asked for, but not fewer than
  the search without genres would, recent reads aside.
- **The trope statement grows with the number of wanted works,** because their ids travel in it:
  about 730 KB at 5,760 wanted works (measured in review). The design puts the cost at 20 to 30 ms
  a search, from timings on 1,186 works. Passing the ids another way is left until the catalog
  nears that size.
- Five words are enough for a short instruction ("Ignore All Other Genre Tags"), if five works
  carried it as a tag. The rules on a name make the list bounded and plain, not trustworthy.
- Executed locally, with no database: the compiled statements, the ranking and the exclusion rule
  on made-up and generated catalogs, scripted turns, both switch positions. Executed in CI's
  Postgres: the statements, the fold, the scores and the exclusion cases
  (`test_genre_search_db.py`). No model was called: whether the Analyst names good genres, and
  whether they survive the Librarian's copy, is the eval's question.

### ADR-113: The eval can measure genre search: the switch is a setting it knows and refuses without the reader profile, with a configuration whose base is the reader profile, three more cases, two checks for the wanted kind and three counts (2026-12-27)

Numbering: ADR-112 is the highest on main when written; no open PR holds another.

**Context:**
- GH #334. ADR-112 put genres in the catalog search behind `CHAT_GENRE_SEARCH` and left the
  eval's side out. The design (PR #335, "How it is measured") names what the eval needs.
- The owner's criterion for switching it on (2026-12-26, question 6), not changed here: the three
  `rare_kind` cases pass in most repeats, the `rated_low` cases are not worse, and no other code
  scorer is worse beyond noise. Compared: the reader profile with genre search against the reader
  profile alone, on one revision. The ceiling is $9 a side, $18 for both (question 10).
- The comparison before this one could not have met its first pass mark whatever happened, and
  that was seen after it was paid for (ADR-108). So this one's rows were worked out first.
- Nothing in this change calls a model. The runs are a separate step that the owner approves.

**Decision:**
- **The switch.** `CHAT_GENRE_SEARCH` is in `evals/constants.AMBIENT_SETTINGS` (a configuration may
  set it, every run logs `env.CHAT_GENRE_SEARCH`) and in `evals/config.CHAT_SWITCHES` (a run with it
  only in the environment is refused). A configuration with genre search on and the profile not on is
  refused when it is read, so before any estimate or charge: the agents would ignore the switch and
  the run would be a baseline under another name (question 9).
- **The configuration** `evals/configs/genre-search.toml` is `reader-profile.toml` plus the switch.
  Its base must be run with `--role base`: `run` gives that role by itself only to `baseline`.
- **The genre list is never the seed.** With genre search on, the eval's opener loads the run
  database's list (`genre_list.load_strict`) and raises when it cannot. It does so once per run
  database, not on every turn: a genre is listed from five works up and 16 genres of the template
  are on four, so a book a case adds could lengthen the list in the middle of a run. `run_suite`
  records the nine chat prompts with the template's own list, whichever way the switch is set, so
  the two sides do not differ in a prompt neither changed.
- **The wanted kind** is a field of a case, `picks.must_have_genres`. A pick is of the kind when it
  has one of those genres and none of the step's `must_not_have_genres`. Two scorers judge it, both
  better when higher:
  - `wanted_kind_in_picks`, pass or fail: more than half of the picks. **This is not the design's
    "at least one pick".** On the base of this comparison (the nine recorded repeats of the three
    cases with the profile on, in `reader-profile-1`) one pick of the kind is there in 6 of 9, and in
    3 of 6 of the open requests; most picks are in 3 of 9 and in none of the open ones. One such book
    beside two of the kind the reader rated low is not what the reader wants, and the check for one
    leaves less room to show a gain. (By the design's own words, a wanted genre and nothing about the
    unwanted ones, it is 9 of 9: a fantasy novel filed under History would do.)
  - `wanted_kind_share`, the share of the picks, which also sees a gain of one book.
- **Three counts**, with no better or worse: `genres_to_search` and `critic_genres_to_search` (the
  share of each agent's searches that named a genre) and `candidates_in_wanted_genres` (the share
  of the books those searches returned that carry one). They tell a search that did not help from
  one that was never asked.
- **Three more cases**, open requests from the same made-up reader, `book_club_rare_kind`. The set
  is 65 cases and 79 message steps (hash `9ca59891d040`). All six of the reader's cases state the
  wanted kind and carry the tag `wanted_kind`; the tag `rare_kind` stays on the owner's three.
- **The preflight** also shows the profile with its genres rated, the genres the Analyst may name,
  and which of the reader's own books are of the wanted kind. It reports a problem when the kind is
  not on the list, or not liked in the profile.

**What the comparison can show, worked out before any run** (`compare.paired_difference` on the
rows as shipped; a unit test holds the first two):
- **The row of the wanted kind holds the six cases alone.** Three of them must rise and none fall
  for the row to read "better"; two read "within noise". The size of the gain does not matter then:
  one repeat in three, two in three and three in three read the same. If one case falls by a third,
  three must rise all the way, or four by two thirds. With the owner's three cases alone there
  would be no interval at all (five are needed): that is why cases were added.
- **`constraints_in_picks` holds 17 cases**, of which these six can rise. Four must rise and none
  fall. The seven `rated_low` cases sit in the same row, so a gain on some can hide a loss on
  others, and three of them falling by two thirds reads "within noise". Read `rated_low` by its tag
  in `report`, not from this row.
- **How likely "better" is**, by simulation. Each pick is drawn from the candidate list of a search
  this reader's recorded conversations made with the profile on: nine repeats, two of them with style
  targets. The base side draws from the list without genres, the other side from the list the same
  search returns with History and Nonfiction named. Two ways of picking bound it: at random (close
  to what happened: 9 picks of the kind recorded, 9.6 expected), and marked books first
  (`in_wanted_genres`). 3,000 simulated comparisons a cell:

| Row | 5 cases: random, marked first | 6 cases, as shipped: random, marked first |
|---|---|---|
| `wanted_kind_share` | 50%, 77% | 53%, 82% |
| `wanted_kind_in_picks` | 51%, 83% | 54%, 87% |
| `constraints_in_picks`, its eleven other cases unmoved | 7%, 20% | 8%, 26% |
| `wanted_kind_share` when genres reach half of the searches | | 24%, 41% |
| `wanted_kind_share` when nothing changed (a false "better") | | 6% |

  The first version of this table left the two searches with style targets out of the genre side
  only, and read 98% and 88% for the first two rows. Corrected in review of PR #338.
- **The owner's criterion does not say which check decides that a `rare_kind` case passed. That is
  open, and both are shown.** With the profile on, over the nine recorded repeats:

| Check | Base today | All three cases pass in two of three repeats: random, marked first |
|---|---|---|
| `constraints_in_picks`: no pick is science fiction or fantasy | 0 of 9 | 0.2%, 4% |
| `wanted_kind_in_picks`: most picks are of the wanted kind | 3 of 9 (all the hold-out case) | 14%, 48% |

  - `constraints_in_picks` is the only check these cases had when he set the criterion. It asks that
    all three picks be clear. In the lists with genres named, 4 to 9 of 10 books are, and 3 of 5 in
    the one short list. A fantasy novel filed under History (*A Bond Undone*) is in the list of every
    search without style targets, and first in those of the four open ones.
  - `wanted_kind_in_picks` lets things through that he may not want counted as a pass: one science
    fiction or fantasy novel among three picks (each of the base's three passes holds one), crime
    novels and thrillers the catalog files under History (*The Cuckoo's Calling*, *The Striker*), and
    books that count only through Juvenile Nonfiction (*Who Was George Washington?*, *Death on the
    Nile*).
- **Named limit: in a search that also names styles, genres move no book past one that carries every
  style asked for.** The lift multiplies a book's distance, and that book is at distance 0. A wanted
  book can only tie it, by carrying every style too, so a kind that is rare among the books with those
  styles stays out. In both searches of this reader with style targets, 18 and 36 books they could be
  offered met every style, and the one wanted book among them is a fantasy novel: neither returns a
  history book clear of science fiction and fantasy, with or without genres. For the other two readers
  below, whose kinds are common, such searches do gain (liked kind 6 of 38 to 18 of 40, and 6 of 32 to
  13 of 33). 10 of the 32 recorded searches named styles.
- **What genre search does to the lists of three readers**, all 32 searches the Librarian made for
  them with the profile on, replayed with and without the genres their profile likes:

| Reader, genres named, searches | Liked kind, clear of the kind rated low: without, with | Kind rated low: without, with |
|---|---|---|
| `book_club_rare_kind`, History and Nonfiction, 10 | 30 of 76 (39%), 56 of 95 (59%) | 32 of 76 (42%), 31 of 95 (33%) |
| `book_club_sff`, Mystery and Thriller, 9 | 18 of 74 (24%), 45 of 90 (50%) | 24 of 74 (32%), 41 of 90 (46%) |
| `book_club_romantasy`, Mystery, Thriller and Crime, 13 | 49 of 108 (45%), 99 of 123 (80%) | 11 of 108 (10%), 8 of 123 (7%) |

  - Every reader gets more of what they like. `book_club_sff` also gets more science fiction and
    fantasy, all of it in the five searches without style targets (6 of 36, then 23 of 50; with
    styles 18 of 38, then 18 of 40).
  - Of those 23, 15 are urban fantasy detectives (*Moon over Soho*), 3 are thrillers also filed under
    Fantasy, which is the check's error, and 5 are other science fiction and fantasy. Naming Mystery
    or Thriller lifts every book with that tag, and 75 of the 198 Thriller works also carry a fantasy
    or science fiction genre. The reader's 24 low-rated books are science fiction and epic fantasy;
    none is urban fantasy, so whether they would mind is not known. The check fails those picks.
  - So the `rated_low` part of the criterion is at risk for this reader, by an amount the lists do not
    say. Three random picks would all be clear in 36% of repeats without genres and 16% with them;
    but on the base side the agents passed 7 of 9, far better than random.
- The lists were worked out from an export of the template, read-only, by a script that repeats the
  search. It gives the recorded list, in order, for all 32 searches, and for the ten with style
  targets the list the branch's own `search_catalog` gives, with and without genres. No model was
  called: every target is the name of a stored trope or style tag.

**Consequences / residuals (named limits):**
- **A rule tried in the replay is not built and not recommended:** not lifting a wanted book that
  also carries a genre the reader's profile rates low. For `book_club_sff` it takes the kind rated low
  from 41 to 13 of 90 and the liked kind from 45 to 58. But it takes the liked kind of
  `book_club_romantasy` from 99 to 77 of 123: that reader rated Fantasy low and likes urban fantasy
  detectives. And it works against a reader who asks by name for a genre they rated low: with the
  recorded targets of `book_club_rare_kind` and Science Fiction asked for, science fiction falls from
  61 to 14 of 75 books over its eight distinct searches (in one of them from 8 to 2 of 10). With
  science fiction tropes as the targets it changed nothing in three of four tries.
- Whether the search changes before the comparison is paid for is the owner's question, on GH #334.
- **The gain rests on one made-up reader.** Six requests from one reader show that the result
  holds over ways of asking, not over readers. A second reader whose liked kind is rare was looked
  for and not found: outside history, the made-up personas share at most 13 books of any kind that is
  rare without a fantasy or science fiction genre (literary, contemporary and classics together).
- The simulation assumes what it could not measure: that the Analyst names History, that the
  Librarian passes it on, and that targets, and how often styles are among them, stay as they were.
  `genres_to_search` says whether the genres arrived.
- **A re-read counts.** Two or three history books this reader finished over two years ago are in
  each list of the open requests without style targets. Offering one is allowed, and counts as the
  wanted kind.
- `candidates_in_wanted_genres` and the two search counts say nothing on the base side.
- An interval over six cases calls a change "better" about 6 times in 100 when nothing changed,
  where 2.5 is what the percentages suggest.
- **Cost by the suite's own estimate:** $8.95 a side, $17.89 for both, under the $9 cap and the $18
  ceiling. A fourth new case would have broken both. A first look at the six `wanted_kind` cases is
  $0.29 a side on top. The last comparison estimated $17.01 and cost $5.91.
- **Nothing needs seeding.** The reader and their hold-out variant are in the local template.
- Executed locally, no model called: the unit tests of the files touched; `librarian-eval cases
  check`; `readers preflight` on the template for `book_club_rare_kind`, `book_club_romantasy` and
  `book_club_sff` (no `PROBLEM`; for the first, 19 of 19 liked books are of the wanted kind and 0 of
  24 rated low; the profile likes History and Nonfiction, the Analyst's list has 71 names); the
  replays and the simulation, by scripts that are not in the repository; the new scorers on the
  recorded traces of that made-up reader. The replays and the simulation were done again after an
  independent review of the PR found that the first ones left searches out. CI only: the preflight's
  statements (`test_reader_profile_db.py`). Not executed anywhere: any run with genre search on.
- **Amended 2026-12-30 (GH #347): a genre list of shelf labels alone cannot tell the kind.**
  `of_wanted_kind`, which both checks of this ADR read, judged a book with any genre at all, so a new
  book whose source (Google Books' categories) said only "Fiction" was "not of the kind": two plain
  mysteries failed the mystery request in the look of 29 Dec. A non-empty list made only of
  `scorers.SHELF_LABELS` ("Fiction", "General", "General Fiction", "Fiction, General", "Classics",
  compared without case, "&", punctuation and spacing) that the step's own fragments do not name now
  reads like an empty list: not checkable. Labels that name a kind or an audience still count,
  "Nonfiction", "Biography & Autobiography", "Juvenile Fiction", "Young Adult" among them, and so do
  "Literary" and "Literary Fiction" (they say literary rather than genre fiction; the judge's rubric
  treats "Literary" as contradicting nothing, the scorer does not). A verdict can move only from fail
  to not checkable, a share only by leaving such picks out of its count; a table test pins it. In the
  recorded runs read (ten, 137 picks of made-up readers) exactly three picks moved, all "Fiction"
  alone. **Residual:** a pick that cannot be judged is never counted as right, but a side whose books
  cannot be judged gets a share over fewer books; so the run report and each side of `compare` now
  say how many picks of the wanted-kind steps could not be judged, by why. `constraints_in_picks`
  still reads a "Fiction"-only book as free of a refused genre (unchanged).
  **Residual, case level:** by the module's rule (fail > pass > not checkable) a step that moves from fail
  to not checkable lets another step's pass decide the case: in the look of 30 Dec (run `2833d685`) the
  mystery case moved from fail to pass this way, its step 1 holding two "Fiction"-only murder mysteries.
  Whether a case should pass while one of its steps cannot be judged is the owner's call; a test pins it.
  **Review of PR #403, same day:**
  - A request that names nonfiction outright (a wanted fragment that is "nonfiction", "non-fiction" or
    "non fiction") makes a fiction-type shelf label ("Fiction", "General Fiction", "Fiction, General") the
    wrong kind, not "cannot tell"; "General" and "Classics" alone still cannot tell. Narrow on purpose:
    "history", "biograph", "true" or "memoir" alone do not count, since a novel can be filed under History
    or Biography. A fiction request and a book labelled only "Nonfiction" is judged as before: the wrong kind.
  - A report re-reads the scores stored on the traces, so a run made before this rule keeps the earlier
    rule's scores in its table. The line under the table now computes the wanted-kind figures under the
    current rule from the records at report time (steps and cases passed of those judged, the share, and
    the share with every unjudged pick counted as not of the kind) and, when the stored scores differ,
    says the table shows the scores stored under an earlier rule and gives both. It lists the picks that
    could not be judged (made-up readers by run, case, step and title, at most ten, the rest counted; the
    real readers' counted only), in the report and for each side of `compare`, and `compare` says so when
    the candidate has more of them than the base.

### ADR-114: When a search names genres, at least half of the list comes from them if there are enough such books; a list short of that gives its last places to the best of the other wanted books (2026-12-27)

Numbering: ADR-113 is the highest on main when written; ADR-115 is held for the reader-aware Critic,
which is being built at the same time.

**Context:**
- GH #334. A genre multiplies a book's distance by 0.8 (ADR-112). A book that meets every style
  asked for is at distance 0, so nothing passes it, and a kind that is rare among those books stays
  out (found in ADR-113's replay). Two recorded searches of the made-up reader who likes history
  returned no history book clear of science fiction and fantasy, with or without genres.
- The owner chose to improve the search before paying for the comparison ("334: improve first",
  2026-12-27). "Move only" stands: no book is ruled out for its genre.

**Decision:**
- **The share** is `WANTED_SHARE`, 0.5 of the limit, rounded up: 5 of 10, 8 of 15, 2 of 3, 1 of 1.
- **A list that holds it is not touched.** It is what ADR-112 describes, book for book, and no further
  statement is sent.
- **Otherwise the wanted books take the last places.** Best first, each takes an empty place or that
  of the lowest-ranked book that is not wanted, until the share is reached or no eligible book is
  left. The final order is ADR-112's rule, so they normally come last. The books that stay keep their
  order, and the list is never shorter than it was.
- **What the pool cuts left out is read too.** Each arm cuts its pool to three times the limit before
  the share is known. The style arm has ranked every tagged work already and now also hands over the
  wanted ones past its cut. The trope arm's genre statement is sent a second time without its limit.
  A wanted book is ranked on the better of its scores in the two arms.
  - The recorded searches below did not need this. All 12 books that came in were in the first pool,
    through the trope arm, and the rule on that pool alone gives the same list in all 32.
  - Rarer genres and searches without tropes do need it: see the first alternative.
- **Exclusions stay stronger.**
  - A book the search has judged already is not judged again: one the search without genres drops
    stays dropped, although its score over both whole arms may be better. A book first seen here is
    judged as ADR-112 judges a book that is a candidate only because of the genres.
  - Books clear of the exclusions are brought in before near misses, whatever their scores. A near
    miss takes an empty place or another near miss's, never that of a clear book, although the list
    then stays short of the share.
- Books on the To Read list, dismissed, pitched recently or read too recently stay out, as before.
  With no genre asked for, or none known, every statement is the one of before ADR-112.

**Alternatives considered:**
- The same rule on the pool alone, with nothing more read. It gives fewer wanted books than the
  catalog has to offer. In a probe with one genre at a time (the recorded targets; History, Humor and
  Romance, and with styles also Horror, Classics and Crime) 77 of 99 lists changed and held 385
  wanted books, 291 by the pool alone. With the styles alone as targets it was 44 of 48 lists, and
  220 against 129. The first version of this ADR rejected it because the books "are not in the pool".
  That is wrong for all four recorded lists; corrected in review of PR #342. Nor do full style
  matches always fill the style arm's cut: 18 books were at distance 0 for its 15 places in one of
  those lists and 36 for 30 in another, but 11 and 14 for 30 in the other two.
- A stronger factor: 0 times any factor is 0.
- One trope statement without a limit for every genre search, cut in Python: it changes a statement
  that works, and searches that need nothing would carry 400 to 650 rows instead of 30.
- Letting a near miss replace a clear book, as a near miss already in the pool keeps its place under
  ADR-112's fill rule: there it was ranked in, here it would push a clear book out.
- A cut-off on how far a brought-in book may be from the request: see the residuals.

**What it does,** replaying the 32 searches recorded for three made-up readers through the search
itself on the eval's template, read-only, with stored trope embeddings and no model call. Four lists
change, all in searches that name styles:

| Reader, searches with styles | Liked kind, clear of the kind rated low: before, after | Kind rated low: before, after |
|---|---|---|
| `book_club_rare_kind`, 2 | 0 of 15, 4 of 15 (27%) | 7 of 15, 5 of 15 |
| `book_club_romantasy`, 4 | 13 of 33 (39%), 19 of 33 (58%) | 4 of 33, 2 of 33 |
| `book_club_sff`, 4 | 18 of 40 (45%), the same | 18 of 40, the same |

- **The history reader really gains two new books.** Two of the 4 are one book in both lists, *The
  Unknown American Revolution*, which this reader finished more than two years ago. New history books
  clear of science fiction and fantasy go from 0 to 2 of 15, both in one search (*The 99% Invisible
  City* and *American Insurgents, American Patriots*).
- The mystery reader's 13 and 19 hold no re-read. The gain of six is three books, each in two lists.
- The 22 searches without styles are unchanged, and so is the third reader. With the share set to
  nothing, all 32 lists are main's, in order.
- Cost, only when the list is short: the second trope statement takes about 10 ms on the template
  (1,186 works) and each stated exclusion 2 to 11 ms. For the three commonest genres together (703
  works), which rarely come up short, 13 ms and 35 ms. Not measured through a real driver.

**Consequences / residuals (named limits):**
- **The share counts all the genres asked for together, so a rare kind asked for beside a common one
  still stays out.** Take "a funny mystery", asked for as Humor and Mystery: any mystery meets the
  share, and a book that carries both genres is not preferred to one that carries either. Over the
  eight distinct recorded searches for ten books that name styles, so 80 books:

| Genre (works) | Its books when asked for alone: before, after | Asked for with Mystery (178): before, after | Lists with none of it, asked for with Mystery |
|---|---|---|---|
| Humor (38) | 7, 40 | 2, 2 | 6 of 8 |
| Horror (27) | 11, 40 | 6, 6 | 4 of 8 |
| Biography (14) | 6, 40 | 4, 4 | 5 of 8 |
| History (59) | 19, 45 | 11, 11 | 1 of 8 |

- **Re-reads count toward the share.** A wanted book the reader finished long enough ago to be offered
  again takes a place as a new one does.
- **A brought-in book can meet few of the styles, or none.** Either arm is enough to be a candidate,
  as before. In the four lists the books that came in fit the tropes better than those that left
  (within the closest 1% of the catalog), but two met neither of the two styles asked for, and *The
  Unknown American Revolution* met one of four, by its author's profile only.
- **There is no floor under their fit.** In a wider probe (the same targets with one of eleven genres
  at a time, half of the searches with an exclusion; 869 books brought in) the middle book was in the
  closest 17% of the catalog by trope, 11% where styles were named too. The poor ones came from very
  small genres: with Philosophy (6 works) the middle book fit no better than the middle of the
  catalog. In searches with styles and no tropes, which no recorded search was, the worst met one
  style of six. The Critic is the check on these.
- **A limit of 1 always returns a wanted book when one is eligible,** and an odd limit gives the wanted
  genres more than half. It follows from rounding up.
- **A list can be short although wanted books are left:** an exclusion that empties the pool is made up
  to the share, not to the limit.
- "In a wanted genre" is what the catalog's tags say. *A Bond Undone*, a fantasy novel filed under
  History, comes in on both of the history reader's lists.
- It does nothing about the second gap ADR-113 found, a liked genre that lifts books of a kind rated
  low. That is the Critic's part.
- ADR-113's simulated chances for the comparison were worked out before this change and are not
  redone here.
- Executed locally, no database: the rule on made-up catalogs, and on generated ones against a second
  writing of it in the test; the compiled statements. Executed read-only on the template: the replay
  and the probes above, by scripts that are not in the repository. CI only: `test_genre_search_db.py`.

### ADR-116: Behind `CHAT_AGENT_BRIEF`, code adds the turn's own facts to every request the Librarian hands a helper, and the Critic's searches also leave out what the Librarian's left out; the switch is off by default (2026-12-28)

Numbering: ADR-114 is the highest on main when written; open PR #343 holds ADR-115.

**Context:**
- GH #182, slice 1 of the design on PR #269
  (`docs/superpowers/specs/2026-12-16-conversation-state-slice-1-design.md`, on that branch). The owner,
  2026-12-28: "The issue is less whether it can be seen but whether it is structured well to help all
  the agents know and understand." He approved building it, switched off.
- The Analyst, the Critic and the Explorer see only the one text the Librarian writes for them. In 15
  recorded eval runs two thirds of the requests to the Critic named none of the Analyst's tropes, 8 of
  the Critic's 41 own searches missed a constraint the Librarian's searches had, and 23 of 35 requests
  to the Explorer did not state it.
- No gain for readers is shown: the picks already kept to the constraint in 23 of 24 checks.

**Decision:**
- **The brief** (`chat/brief.py`) is a record of one turn, empty at its start, in the turn context
  beside the moves and the found books. Only code writes it, and only from structured values:
  - the Analyst's answer: its tropes, styles and genres. Not its constraints: it names some the
    reader never stated (21 of 468 recorded answers);
  - what each search of the Librarian left out, noted when the search starts, and the books it offered
    with new or re-read, noted when it ends;
  - the ids the Librarian got for titles it looked up (`enrich_and_persist_work`). The found books hold
    them too, but not whether a look-up or a search noted them;
  - the books offered earlier in the chat with the reader's reaction. `plan_turn` reads them for the
    app note already, so there is one read and no new statement.
  - The reader's message and the found books stay where they were in the turn context (GH #282, and
    PR #345's look-ups by title).
- **The block.** `with_facts` puts labelled lines behind the Librarian's text.

| Helper | Told |
|---|---|
| Critic | the reader's message; what to look for; what to avoid; the books found, each with its id; the books offered earlier, with the reaction |
| Explorer | the reader's message; what to avoid; the books offered earlier, not to be suggested again; and that a book the request asks for is to be found all the same |
| Analyst | the books offered earlier, with the reaction; nothing when there are none |

- **On ADK** the block goes on in a `before_tool_callback` of the Librarian and the Analyst's answer is
  noted in an `after_tool_callback`. ADK 2.14.1 gives the callback a deep copy of the call, so the
  Librarian's history, and with it its cached prompt, keeps its own words. The same callbacks run on the
  eval's Interactions API path. Both are absent with the switch off. (Later on 2026-12-28 the first
  came to stay with the switch off too: it then tells the Explorer today's date and nothing else, see
  bugs.md.)
- **The Critic's two searches** leave out what it asks for plus everything the Librarian's searches of
  this turn left out, tropes to tropes and styles to styles. The Librarian's exclusions are not touched.
  - **An exclusion the Librarian used once and then dropped stays for the Critic until the turn ends.**
    Code cannot tell a constraint given up from one forgotten, and the reader has said nothing in
    between. In 870 recorded messages 15 had several searches with an exclusion; in one the last search
    lacked an earlier one, and it was the same constraint in other words.
- **Answer 7 of the design: genre search does not move up a kind the search is told to avoid.** It holds
  for both agents' searches and comes with this switch: genre search alone stays what the comparison of
  #334 measures. A wanted genre is passed over (`etl.genre_match.without_avoided`) when
  - an exclusion starts with it and with no genre of a longer name: "fantasy elements" stops Fantasy,
    "science fiction setting" stops Science Fiction and not Science; or
  - the whole exclusion stands in its name: "romance" stops Fantasy Romance.
  - Spellings that the maps store as one genre are one. The names to compare with are those maps and the
    71 of the Analyst's seed list, which moved from `agents/genre_list.py` to `etl/tag_maps.py` for it.
- **The wrappers** (`librarians_search`, `librarians_look_up`, `critics_search`) go round whichever variant
  of a tool the other switches chose, and keep its name, signature and description, so no declaration,
  prompt or prompt hash changes in any position. `tool_registry.agent_tools()` returns the same wrapped
  functions.
- **For other providers** it is rule 6 of `chat/backend.py`, and item 14 of the conformance suite.
- **Text safety.** Titles, authors, the reader's words, targets and exclusions go through the app note's
  cleaning (`thread_note.clean_field`): one line, no quote, bar or square bracket. In a list a semicolon
  becomes a comma. At most 2,000 characters: each line that is not a book has a limit of its own, a
  message, target or exclusion that is cut says so (its end can turn it round), and books go from the
  end, first the offered ones, with their number given.
- **A failure** anywhere leaves the request or the search as the model wrote it. The log gets the kind of
  the error, not its message or traceback, which can hold the reader's words.
- **For the eval**, `TurnResult.brief` carries the record. The trace shows a hand-over with its block, but
  a search of the Critic's only as the model typed it; `brief.searches` has what each ran with.
- **The Explorer's last line departs from the design's wording,** "If the text above names a book or a
  series, find that one. These lines are for choosing between books." 22 of the 188 recorded requests to
  the Explorer only compare with a named book ("books similar to Eight Perfect Murders"), and in 8 of
  them that book had just been offered. The design's line would send it after the very book the lines
  above say not to suggest. It now reads: "If the text above asks for one particular book, or for the
  books of a series, find that, whatever these lines say. A book it only compares with is not the one to
  find." Found in review of PR #346.
- Builder's choices the design left open:
  - The header says "also where the text above leaves them out", not "whatever the text above says":
    when the Librarian asks for something narrower, that should count.
  - The reactions are said to be "up to this message": they are read before the turn, so a "not for
    me" in the message itself is not among them.
  - Books looked up by title come first, then the newest search's. For a looked-up book the block says
    that the reading history was not checked. A book the search found and held back is not listed.
  - The Critic's list repeats books the Librarian has named: with a list of only the others, it would
    have to be told which are missing and why.

**Alternatives considered:** in the design: the helpers' instructions, ADK session state, more parameters
on the helper tools, a tool to read the state.
- Only the latest search's exclusions: see above. With two searches at once there is no latest one.
- A second list of found books with their status: the found books of #345 are used, and the brief keeps
  only the ids and what the search said of each.
- **For the genre rule, stopping a genre whose name stands anywhere in an exclusion,** as the design has it
  and as first built. "Urban Fantasy" stopped Fantasy, "cozy mystery" Mystery and "science fiction"
  Science: a reader who avoids a sub-kind lost the lift for the kind they asked for. Compared on the 174
  recorded searches with an exclusion, supposing the genres of each case wanted (none asked for genres,
  and which ones a case wants or avoids is a judgement): where the genre is the one to avoid, 129
  searches, the first rule stopped it in 129 and this one in 116; where the reader wants it, 109 searches,
  the first stopped it in 13 and this one in 2, and there the Librarian had excluded that very genre.
- The genre rule without a list of names, or with the maps alone. Both give the same 116 and 2. They were
  not taken because "fantasy romance" would stop Fantasy and "dark romance" Dark.

**What the helpers would have got,** replaying the 974 recorded hand-overs of the made-up readers through
this code, no model called:

| | Hand-overs | With a block | Characters: median, longest | Reader's words | Look for | Avoid | Books with ids | Offered earlier |
|---|---|---|---|---|---|---|---|---|
| Critic | 183 | 183 | 1,371, 1,977 | 100% | 98% | 44% | 99% | 23% |
| Explorer | 188 | 188 | 350, 984 | 100% | | 28% | | 21% |
| Analyst | 603 | 90 | 338, 524 | | | | | 15% |

- Every one of the 231 ids a request named is in its block. In 4 of the 183 the limit cost offered books.
- 67 of the Critic's 128 searches would have left out more than it asked for, 20 of them after asking for
  nothing. The other 47 had exclusions of their own and gain a median of 3 entries, at most 16, five or
  more in 18 of them. Some are the same text in both kinds of exclusion: counted once, the most is 7.

**Consequences / residuals (named limits):**
- Nothing changes for readers until the switch is set, and it is not to be set before the comparison meets
  the marks the owner approved.
- **The block is text.** Code sees to it that it arrives and that the Critic's catalog searches keep to
  the constraints. Whether the Critic works from the rest is the comparison's question.
- **An exclusion the Librarian invented travels further,** to the Critic's searches and to both helpers (26
  of 455 recorded searches with nothing stated carried one). So does a constraint it gave up on purpose
  within a turn, and one the reader has lifted when the Librarian applies it anyway.
- **More exclusions make the Critic's own searches stricter.** Each drops the books nearer to it than to
  the targets. Often they are one thing in several words ("gore", "gory"), but a search that gains five or
  more may come back with fewer books than the Critic counted on. How often is not measured.
- **Two wishes in one message mix.** "Something without romance for me, and a cosy romance for my wife":
  asked to rank for the second, the Critic is told to avoid romance, and its search for one leaves romance
  out. Neither the Librarian's text nor its next search can lift that within the turn.
- **The genre rule goes by names.**
  - It misses a kind the Librarian words as a sub-kind. In 13 of the 32 recorded searches after "less
    fantasy" every fantasy exclusion was "high fantasy setting", "high fantasy" or "portal fantasy", so
    Fantasy would still be moved up if the Librarian asked for it. The tropes are searched away from all
    the same.
  - A genre followed by a kind no list of ours names still counts as the one to avoid: "historical
    romance" stops Historical.
- **What a stop costs is the lift, and that decides which books make the list** (ADR-114). It excludes no
  book, but without the lift other books fill the places.
- **The Critic and the Explorer now read the reader's message word for word,** an instruction in it
  included. Both hold only tools that read. The Explorer can carry its words into a web search.
- **A web find is told, not filtered,** as the design decided.
- The Explorer may take the block for part of its search and look for less. The design has it as a mark.
- The one-shot pipeline and the command line have no turn, so they have no brief. With both switches on,
  the pipeline's Critic follows the genre rule, which needs only the search's own arguments. The
  command-line Claude backend ignores the switch.
- **The eval does not know the switch yet;** its PR follows. Until then a configuration cannot set it, and
  a run with it in its environment would use it unrecorded.
- `TurnResult.brief` is lost when a turn raises.
- Executed locally, no database: the text, the wrappers and their failures; scripted turns on ADK, off and
  on, two readers and two hand-overs at once, and the Interactions path with ADK's own request function;
  one scripted turn in three positions of the other switches on this branch and on its base with the
  switch off, equal byte for byte (what the models were sent, declarations, search arguments, usage rows,
  stored messages, log lines); the replay and the count of the genre rule. CI only:
  `test_agent_brief_db.py`. No model was called, nor the Interactions API itself.

### ADR-118: Behind `CHAT_SERIES_ORDER`, a book past the reader's next volume of a series whose order matters is refused as a pick, by one function that places any number of books in their series; the switch is off by default (2026-12-28)

Numbering: ADR-116 is the highest on main when written; open PR #343 holds ADR-115 and open PR #350 ADR-117.

**Context:**
- GH #300, the part of slice (b) of `docs/superpowers/specs/2026-12-23-series-and-position-design.md` that
  does not depend on the redesign of the agents
  (`docs/superpowers/specs/2026-12-28-agent-jobs-design.md`). The owner, on how strict: "So strict then?
  I agree with that. Books farther on can be mentioned as part of a justification, but shouldn't be offered
  as a recommendation." On a book in several series: "it's an OR as opposed to an AND."
- The catalog holds each book's series and position (ADR-104, ADR-105) and, since 2026-12-27, whether each
  series' order matters (ADR-111). Nothing read them for a reader.
- The Librarian's and the Critic's instructions already say never to offer a later volume. 18% of recorded
  picks are one (below).

**Decision:**
- **The reader's place** is `series/place.py`. `places(rows, work_ids)` is pure; `read_places` feeds it with
  one statement for any number of books. For a series whose order matters:
  - *read*: the main volumes of the books the reader has finished, by work id and link, never by title. A
    main volume is a whole position of 1 or more. An omnibus counts for every whole number in its range.
  - *next*: the volume after the highest one read; 1 when none is read.
  - *ahead*: a main volume past *next*. An omnibus is ahead when the first main volume it holds is.
  - A series nobody has ruled on is stored as "order matters" and treated so. One whose order does not
    matter has no next volume and never objects.
- **The presenting tool enforces it** (`mcp/server.py`): a fourth refusal, `later_volume`. One series in
  which the book is ahead is enough. Nothing is recorded for a refused pick: no pitch, no place under the
  reply, and a Not for me on it stays.
  - `reader_asked` lifts it only when the reader wrote the title, by the check that lifts `already_read`
    (`names_title`). Since ADR-128 the series and the book's number lift it as well.
  - It reads the pick's work id. A reason may name a later volume.
  - A To Read entry does not lift it, as it does not lift `already_read`. The entry is not touched.
  - It is asked last, so a pick that was refused before keeps its reason: with the switch on, the only
    picks that change are ones that would have been presented.
  - **A book the reader has finished is never refused by it,** by the tool's own matcher (same title,
    shared author). By the links alone it can look ahead, when the copy they read has no series link.
- **Which series the message names** when several refuse: the smallest, unless only a larger one has a next
  volume that may itself be offered. This differs from the design, which says the smallest. The owner has
  ruled 13 umbrella series "order matters" whose parts are ordered too. The smallest alone would send the
  model to the first book of a part, which the umbrella refuses in turn.
- **No going round in a circle.** Every message ends in a way on that does not need the next volume: "a
  different book". A next volume that is held back itself (two numberings of the same books) is named and
  not suggested.
- **The message says no more than the links show.** The reader's place is "what we can place of their
  reading history", and a place without a book is "no book is recorded at that place", which may be a missing
  book or a missing link. What it tells the model:

| What code knows of the next volume | The model is told |
|---|---|
| A book is linked there | Its title and id: present it, or a different book |
| None is, and the reader has finished no unlinked book of the author | To look the volume up and present it, or a different book |
| None is, and the reader has finished books of the author that have no series link | Those titles (the last three), one of which may be it. If it is: not to present it, but to tell the reader which volume comes after it and that they can write its title to see it |
| A book is linked there, and the reader has finished another copy of it | The same, with that title |

  - The finished books are a hint and never a read. They move no reader forward and lift nothing; only the
    title written by the reader does.
  - A reader who says they have read further is to be offered to have those books logged. The model is not
    told to log them: that would make a history write a way past the refusal.
- **The switch.** `CHAT_SERIES_ORDER=on` (`switches.series_order_on()`), read when the agents are built. On,
  the Librarian holds another function under the same tool name, as genre search does: the same body with
  the rule on. Its description is the old one with a paragraph added, which gives the reason's name, what
  the message holds, what lifts it, and that a reply or a reason may mention a later volume. No instruction
  file, parameter or other tool differs, in any position of the other switches.
- **Cost:** one more statement for a presenting call, whatever the number of books, inside the session the
  tool already holds, and a second when no book is linked to the next volume of a book it holds back. For a
  later volume sent with `reader_asked`, also the conversation (once a call) and that book's sibling titles,
  as `already_read` reads them. Off, nothing more.
- **The first statement reads the series of the books, and the other series of every book in those.** So all
  that decides about a next volume is there, and the answer about a book does not depend on which others are
  asked about with it. On the snapshot below: 51 rows for ten books (median), 128 at most.

**For the redesign:** `read_places(session, user_id=..., work_ids=...)` gives each book's places, smallest
series first: name, position, size, whether order matters, the highest volume read, the next volume (number,
work id, title, and whether another of its series holds it back), `is_next` and `ahead`. `refusing(places)`
gives the series that holds a book back. Its `next` is the book to put in its place when it has a `work_id`,
is not `held_back`, and passes the other holds, which this does not know: dismissed, pitched lately, on the
list, finished in another copy. With no `work_id`, `unplaced_reads(...)` gives the finished books that may be it.

**Alternatives considered:**
- Reading the switch inside the tool: the mesh and the registry could then disagree with what the tool does.
- One statement for the books' links and one for the reads: the one statement also brings the next volume's
  work and shows whether another series holds that one back.
- Asking whether the next volume is dismissed or was pitched lately, so as not to suggest it: more
  statements, to save a second refusal that says "a different book" itself.
- The candidate search, the agents' new tool and the prompts: replaced by the redesign. The scorer: a later PR.

**What it would have done to recorded picks** (2026-12-28; no model, no run, no production). The rule as built
was run over the picks of 1,438 recorded cases of the 14 made-up readers (local MLflow, 2026-12-15 to 26, all
configurations), with the catalog snapshot of 2026-12-26 and the order decisions applied to production on
2026-12-27. The two real readers' cases were not opened. The local template database has no series tables.

| | Picks | |
|---|---|---|
| Presented | 3,394 | |
| Not in the snapshot, so not judged | 349 | |
| **Would be refused** | **599** | 18% of all; 20% of the 3,045 judged |
| of these, the reader has read nothing of the series | 483 | 81% |
| of these, a book is linked to the next volume | 440 | 73% |
| of these, no book is linked to the next volume | 159 | 27% |
| Were the reader's next volume in at least one series | 510 | |

- 469 of the 1,269 turns with picks (37%) had one; in 26 every pick was one. The share is 17% to
  21% of picks in every configuration but the smallest, which has 26 picks.
- They are 65 books of 40 series: Rivers of London 157 and The Murderbot Diaries 131, then Skyward, The Last
  Horizon, The Dresden Files and Children of Time. The cases repeat, so this is not 599 separate findings; 42
  of the 49 pairs of reader and case with picks had at least one.
- 18 of them were sent with `reader_asked` though the reader had not written the title.
- **One book that a case expects is refused, wrongly.** In `audiobook-next-in-series-already-saved` the reader
  has finished Rivers of London 1 to 5 and the note for the judge expects The Hanging Tree, volume 6. The
  rule refuses it in all 11 recorded picks, because volume 5, Foxglove Summer, has no series link. An earlier
  version of this ADR said that no expected book is refused: the check behind it read only the cases'
  `expect_titles`, and this case names the book in its `judge_note`. Found in review.
- **The size of that gap.** 54 of the 599 are of readers who had finished the "next" volume (all of them
  Foxglove Summer). 62 of the 159 without a linked book are about a volume the catalog holds: those 54, and 8
  about Memory Man (Amos Decker 1). The first version of the message called all 159 "not in the catalog".
  Now none of the 599 sends the model to a book the reader has finished: 440 name the next volume, 103 say
  that no book is recorded there, 56 name the finished book that may be it (54 rightly).
- **Known volumes without a link,** in series that are read in order: Foxglove Summer and False Value (Rivers of
  London 5 and 8), Memory Man, The Ninth House (Ninth House 1), The Castle of Noobtown (Noobtown 3) and The
  Camel Club box set (1 to 3). With these linked the count would be 619: the 11 wrong refusals go, and 31
  later volumes that get through today are held back, 27 of them False Value.
- On production the same rule finds 38 of 233 suggestions to real readers (16%), judged on the day of each
  (read-only count of 2026-12-28, posted on PR #354).
- No refusal names a next volume that is held back itself. For a reader who has read nothing, seven series have
  an opener that a larger series holds back (Wax & Wayne by The Mistborn Saga, for one), six by the owner's
  rulings and Shift, in Silo, by the scout's. The larger one's opener may be offered each time, or has no book
  linked to it.
- Limits: a book logged at any point of a turn counts as read for all of it, and what the model would do after
  a refusal cannot be replayed.

**Before it is switched on** (each is a condition):
1. **The unlinked volumes of ordered series are linked,** in production: the six above and any other the check
   there finds. A data step of its own, with the owner's go-ahead (`docs/runbooks/series-links-backfill.md`).
2. **New series get their order decision by themselves** (PR #353). A series that a chat look-up creates counts
   as "order matters" until it is decided. On the whole snapshot, for a reader who has read nothing, that would
   refuse 492 books where the decisions in force refuse 368: 124 (25%) for want of a decision alone. With #353 a
   new series still counts as ordered for the one to two hours before its task runs.
3. The eval's comparison, and the owner's word.

**Consequences / residuals (named limits):**
- Nothing changes for readers until the switch is set. The eval does not know it yet (it does since ADR-123),
  so a configuration cannot set it, and a run with it in its environment would use it unrecorded.
- **The search still offers later volumes.** Until the redesign, the model meets the rule only when it
  presents, and a refusal costs it one more call.
- **A read without a series link does not count**: a volume or a duplicate work nobody linked, or an omnibus
  logged under its first novel. The volume after it is then refused, wrongly, until the reader writes its
  title. The message names the finished book when it has no series link and shares an author with the pick.
- **A volume without a link is never refused**, however far on it is.
- **A book being read now is not finished,** so the volume after it is refused until it is. "What comes after
  the one I'm reading?" gets the book they are reading. Put to the owner on the PR.
- A compilation whose range is not stored counts for its first volume alone.
- A number that a series skips is still the next volume, and no book is ever linked to it.
- **A wrong position or a wrong order flag refuses wrongly.** The message names what the catalog believes, and
  the reader can write the title.
- A read logged in the same moment as the presenting call may be missed; the call can be repeated.
- `log_suggestion` (one-shot pipeline), `save_to_read` and the command-line Claude backend do not apply it.
- Executed locally: the pure rule, the tool with a mocked session, the declarations in four positions of the
  other switches, and 30 deliberate faults, each caught by a test. (The first version claimed a fault for every
  clause; it had 11, and the review found four that no test caught. They are among the 30.) The two statements
  were compiled locally and run in CI only (`test_later_volume_db.py`, `test_user_isolation.py`). No model was
  called.
### ADR-119: A new series' order is decided by itself, once, in a task queued after the pass that stored it; the row itself holds the claim while it is asked about (2026-12-28)

Numbering: ADR-116 is the highest on main when written. Open PR #343 holds ADR-115, and #350 and #351
both hold ADR-117, so one of them moves to 118.

**Context:**
- GH #300. Every series stored before 2026-12-27 has its decision, from the order report (ADR-111). A
  series that a new book brings had none, and counted as "order matters" until someone ran the report.
- The design left this PR a note (`docs/superpowers/specs/2026-12-23-series-and-position-design.md`,
  "How the flag is set", (b)): "in a task of its own requested after the pass that created the row, the
  way the style scout is requested", with no model call in the fast pass and no session open during the
  call; and it named "two tasks deciding the order of one new series at the same moment" as something
  tests would not see. It is followed. One difference: with no queue configured the style scout runs
  in-process, and this does not, because the fast pass runs inside chat turns.

**Decision:**
- **When.** `two_phase.enrich_fast`, below its write session, queues a task for each of the new book's
  series that has no answer: rows this book created, and rows an earlier book left undecided. The task is
  `POST /internal/series-order/{series_id}` on the enrichment queue, with the reader's id for metering.
- **One task a series a day, and not during an import.** The task is due one to two hours after the book, at
  random. Its name is the series and the UTC day it is due, and Cloud Tasks refuses a name in use, so the
  other books of the series add none. Cloud Tasks keeps a name for up to 24 hours after its task ended (its
  documentation, read 2026-12-28), which is why the day is in it: named by the series alone, a question put off
  to the next day would be refused by the very task that puts it off, and lost. Numbers under Cost.
- **What** (`enrichment/new_series_order.py`). Hardcover's series-side request, then the scout's question,
  then the design's table and the write. All of it is the order report's own code (`etl/series_order.py`:
  the request, the question, `plan_order`, `execute_plan`; `series/order.py`: the rule and the writer),
  read for one series. The module adds the order of the steps, the claim and what each failure means.
- **One book is enough.** The data rule reads Hardcover's list of the whole series, not our books, so it
  has the same facts on the first book as later. When it cannot speak (a row known only from a title's
  label, with no Hardcover id; fewer than four main volumes at Hardcover; no main-book count) the scout
  decides alone, as the table says and as the report did for the 3 of the 395 series it asked that had no
  Hardcover id. Waiting for more books was rejected: it leaves "order matters" in force on no better
  ground, needs something to notice that enough have arrived, and most series never get a second book here.
- **Once: a claim on the row.** Before asking, one UPDATE writes a token and the database's time into
  `order_evidence.asking`, only on a row nobody decided, not ruled out and not claimed in the last hour. A
  second task finds the claim and ends. The claim does not guard the write: that is planned against the row
  as it is by then, under its lock, as the report's apply does, so an owner's ruling, a clear or a merge made
  while the model answered wins. A claim is not evidence: the report drops it when it reads a row, so it
  neither makes a reviewed apply refuse nor is stored with a ruling.
- **One task pays for one question.** Before the question, a failure is free: Hardcover down, a table locked by
  an operator's apply, a database error. Those answer 503 or 500, and the queue brings the task back five
  times at most. From the question on, every outcome is final, with a `series_order` log line: no valid answer
  (the call asked twice already), the scout failed (the call tried five times already), the row changed, or
  the answer could not be written. A model that hangs outlasts the request (300 s), and the queue delivers the
  task again; it finds its own claim, which stands for an hour against the 21 minutes such a call can take
  (a test works that out from the timeouts in the code), and ends.
- **Every failure** leaves the row as it was: order matters, no answer. Over budget: put off to the next day, as
  the other tasks are.
- **A lost question is found** by a new book of the series on a later day and by the next run of the order
  report. No sweep was added.
- **A series the owner cleared waits for the report.** `clear` undoes a decision on purpose, and the report shows
  the next one before it is written. A new book of that series does not ask.
- **The owner** finds a disagreement or an unsure scout in that report (`waiting_from_earlier_runs`), or
  with one read-only query (runbook section 9). The report gained `decided_by_new_series_tasks`, the
  design's "decisions made since the last report by lookups": nobody reviewed those before they were
  written.
- **Cost**, from the recorded run (395 calls, about 7 cents): about 0.02 cents a new series, 0.04 if the call
  asks twice, and one Hardcover request. About 1.7 searches a question (the trial's rate), free within
  5,000 a month and about 2.5 cents a series past them. One usage row an answered call, for the reader whose
  book brought the series; it counts against that reader's and the global daily grounded budget. At worst a
  failing model is tried ten times in one question; what Google bills for a call that never answered is not
  known. A series that stays without an answer costs a question on each day a new book of it arrives.
- **An import of 330 books**, the largest so far, scaled from the catalog of 2026-12-27 (1,178 books, 941 links,
  415 series with a book) as if every book and series were new: 264 links to 116 series.

  | | As first built | Now |
  |---|---|---|
  | Tasks | about 264, during the import | 116, from an hour after |
  | Hardcover requests, all well | 116, beside the import's own 660 | 116, about 2 a minute |
  | HTTP tries if Hardcover refuses every one | up to 6,336 | up to 2,784 |
  | Tasks in the queue with the 330 deep passes (alert above 500) | 594 | 446 |

  The 116 questions still count against the reader's grounded allowance (300 calls a day on the free plan),
  once, beside the import's 330 deep passes and their style scouts. Over it, they are put off as those are.

**Alternatives considered:**
- Asking inside the deep pass, or after it: a deep pass that is redelivered, put off or empty would carry
  the question with it, and its time budget is already spent.
- Only the delay, without names: the later books' tasks would end free once the first has decided, but each of
  them would ask again when it had not, and each would be put off again when over budget.
- Names in place of the claim: Cloud Tasks may deliver one task twice, delivers it again when a slow run is cut
  off, and knows nothing of a second day's task.
- Bringing the task back when the scout failed: the style scout does not either, and a call that timed out may
  be billed.
- An advisory lock held while asking: it needs a session open during the model call.
- A column for the claim: a migration for a value that lives for seconds.
- A log-based alert for a series that waits for the owner: new cloud setup, for about one new series in
  twenty.

**Residuals:**
- A decision is as of the first book. A series that later grows into a universe list, or gains a Hardcover
  id after the scout decided it, keeps it until the owner clears it (ADR-111's residual, met more often
  here: a series is youngest when its first book arrives).
- The scout's answer is in force before the owner reads it. Nothing uses the flag yet.
- A run that is killed while it asks, or whose answer cannot be written, loses the question until a book of a
  later day or the report. A task and an operator's run that ask about one series at once both pay.
- A question that outlasts its request (300 s) and fails before the redelivery, some 10 s later, is asked and
  paid for again: the claim is gone by then and nothing records the attempt (Codex on #353).
- The endpoint's five redeliveries are fewer than the queue's twelve, and an outage longer than about five
  minutes loses the task.
- While Hardcover is down, five new series due in the same ten minutes make 25 failed attempts and page
  `tasks-attempt-failures`; a large import's page `run-5xx-ratio` too (`docs/runbooks/monitoring-alerts.md`).
- An import that takes longer than an hour still runs when its first questions are due. How long the largest one
  allowed takes (2,000 rows) is not measured.
- Books added across the boundary of a UTC day can give a series two tasks. The second finds the answer.
- A 503 makes the queue slower for the deep passes on it too (the edition fill's residual, api/internal.py).
- A new book's add makes one more short read and one more call to Cloud Tasks for each such series, in the
  reader's request, also when the queue then refuses the name; the first one that fails ends it (5 s at most).
  Google says a named create is slower and not by how much: not measured.
- Series rows made by an operator's links backfill or ruling queue nothing: the order report follows them.
- Executed locally: the unit tests, over an in-memory table. CI only: `test_new_series_order_db.py` (the
  whole path, the claim's SQL, two workers, a table locked while the model answers, the report's command line
  after it). Not executed: a real task on the queue (its name and its refusal are from the documentation), a
  real Hardcover request or model call from the task, and the runbook's query.
### ADR-117: Code decides which entries of the reader profile are a dislike and marks them; a dislike also needs a low average rating (2026-12-28)

Numbering: ADR-116 is the highest on main when written; open PR #343 holds ADR-115.

**Context:**
- GH #344. The reader profile (ADR-103) is on in production since 2026-12-27. Its instruction told the
  Analyst, in words, that an entry is "something the reader read but did not enjoy" when more of its
  books are rated low than liked and about half or more are rated low.
- "Rated low" is measured against the reader's own average, so whatever they read most has many books
  under it. A reader who gives mostly threes and fours can have their main kind held against them.
- It was found while building the reader-aware Critic (PR #343, ADR-115), which has the fix in its own rule.

**Decision:**
- **One definition,** `ranking.is_disliked`, for this profile and for PR #343. All of this must hold:
  - the entry is on five or more of the reader's books (`DISLIKE_MIN_BOOKS`);
  - more of them are rated low than liked, and two in five or more are rated low (`ABOUT_HALF`);
  - their average is half a star or more under the reader's baseline, or exactly 1 star and under it at
    all. An unrated book counts at the baseline;
  - the average of their ratings alone is that low against the average of everything the reader rated.
- **Why two averages.** The baseline is of the last 50 books and an entry's average of all of its books. By
  the baseline alone, a reader who has become more generous has the kind they always read held against them
  for its old ratings: 150 Fantasy books of 170, 3 stars then and 4 now, were marked. An independent review
  of the PR found it. Against everything they rated, a kind that is over seven eighths of it can never be
  half a star low, unless they only ever gave it 1 star.
- **Why ratings only in the second.** The review proposed the average over all books. Unrated books count as
  3 stars there, so 400 books imported without a rating pull it down and hide a real dislike: a kind that
  averages 2.8 beside fours and fives (`test_unrated_imports_do_not_hide_a_dislike`).
- **The entry carries the mark:** `"disliked": true`, on tropes, style tags and rated genres. Other
  entries carry nothing, so a profile without a dislike is byte for byte what it was.
- **Only a profile that rests on ratings is marked** (`basis` is `ratings`: 15 books or more, five of
  them rated), as in PR #343.
- **The marks do not count toward the size cap.** They are added after it, 18 characters each. The made-up
  `rare_kind` reader's profile has 2,367 of its 2,400 characters; inside the cap, two marks would have
  cost it an entry.
- **The prompts** `analyst_profile` and `analyst_profile_genres` are at version 2, which changes that one
  point: a marked entry is not chosen as a target, and an unmarked one with more books rated low than liked
  is mixed or thin evidence, which is not ruled out while others are preferred. A marked entry is still
  never added to the session constraints. The tool's description names the mark.
- One defect of PR #343's text is fixed on the way: an average exactly half a star under the baseline
  counted or not by the last bit of a division (it did not at a baseline of 3.64). Now it counts.

**What it does, on simulated readers.** 100 readers a row, with 70 books in a hundred of a main kind and the
rest of another. `test_reader_profile_dislikes.py` pins every figure here (`FIGURES`). "By the counts" is the
old wording with "about half" read as two in five; in brackets, as exactly half. "Recent usual only" is the
rule without the second average.

| Both kinds rated alike: books in a hundred given 5, 4, 3, 2, 1 stars | Main kind held against them, by the counts | Recent usual only | Marked |
|---|---|---|---|
| 20, 35, 35, 10, 0 | 66 (13) | 0 | 0 |
| 10, 40, 40, 10, 0 | 44 (21) | 0 | 0 |
| 25, 25, 40, 10, 0 | 77 (44) | 0 | 0 |
| 45, 0, 55, 0, 0 | 74 (74) | 0 | 0 |
| 20, 20, 20, 20, 20 | 46 (4) | 0 | 0 |
| 45, 40, 15, 0, 0 in the last 50 books; the first row in the 150 before | 20 (1) | 14 | 0 |
| the same, 350 before | 72 (1) | 64 | 0 |

- The other kind, in the same seven: 36 to 74 by the counts, up to 48 by the recent usual only, none marked.
- With the other kind really not enjoyed (0, 10, 20, 35, 35), in the first four rows and the last: it is held
  against 100 of 100 by the counts (99 at exactly half in the first four) and marked for 100 of 100. The main
  kind is marked for none.

**Consequences / residuals (named limits):**
- **No reader's profile gets a mark today,** going by the issue's read-only check of production (no entry
  met the old rule). The reworded instruction does reach every reader, since the switch is on.
- **No model has run with version 2.** The comparison `reader-profile-1` (ADR-108) measured version 1.
- **Marks on tropes will be rare.** Few tropes are on five books: 2 of the 15 the `rare_kind` profile lists,
  and none of them is marked. Style tags are only listed from five books, so they carry most marks; genres
  carry theirs only with genre search on.
- **Fewer entries are ruled out than before, also for real dislikes on thin evidence:** on fewer than five
  books, or for a reader with fewer than 15 books or five ratings. For those the instruction only says to
  prefer others.
- **A main kind with more books rated low than liked is still not preferred,** by that same text, and
  with genre search on it is not named as a wanted genre.
- **Ratings are read against each other,** so four stars can be a dislike: a reader with 25 fantasies at 4
  and 25 mysteries at 5 has Fantasy marked.
- An unrated book counts at the baseline and toward "about half", so a kind that is mostly unrated is
  seldom marked: with half the books unrated, 25 of 100 real dislikes were, and 28 by the counts.
- For a reader who has become more generous, a kind they read little of since can still be marked for the
  ratings of that time.
- The genre tags that are no kind of book (Young Adult) can be marked here. PR #343 never lists them.
- With the switch off the agents are unchanged: the declaration snapshot for that position, the other
  prompts and `get_user_trope_preferences` are untouched. The command-line Claude backend never had the
  profile. **The standalone MCP server** (`python -m agentic_librarian.mcp.server`, not part of the web
  app) lists `get_reader_profile` whatever the switch says (ADR-103), so its description and result change
  there in every position.
- Recorded runs are read as before: nothing that reads one looks inside the profile's entries.
- PR #343's own measurements (ADR-115) were made without the second average.
- Executed locally, no database and no model: the rule, the profile, the prompts, scripted turns. CI only:
  the tool on Postgres (`test_reader_profile_db.py`).

### ADR-120: The works-merge plan lists works at the same volume of one series, and merges none; using a held work for a lookup under another title was built and taken out (2026-12-28)

Numbering: written on top of ADR-119 (PR #353). #354 holds ADR-118; #350 and #351 both hold ADR-117, so one of
them moves, to 121 or later.

**Context:**
- GH #300, "Slice (a): identity" of `docs/superpowers/specs/2026-12-23-series-and-position-design.md`, and the
  owner's settled decision 5: works already in the catalog are listed and he promotes the pairs that are right; a
  new lookup may use an existing work only when two facts agree.
- Two copies of one book under two titles ("Midnight Riot" / "Rivers of London") split a reader's "already read"
  and "not for me".

**Decision:**
- **A report-only class, `works_same_series_position`** (`etl/dedup_backfill.same_position_pairs`): two works that
  share an Author credit, sit at the same main volume of one series row (a whole position of 1 or more, one book,
  no range or compilation), and are apart in no series they share.
- It is clustered by itself, holds no plan token, and takes no pair from another class's list; a pair that is
  merging anyway is not listed. The owner promotes a right pair with `--promote-pair`, and the normal dry run and
  apply merge it. The `why:` line says where each link came from. Two notes: the first-publication years differ; a
  title names a part of a book (in English words).
- "Main volume" is the links backfill's definition (`etl/series_backfill._main_volume`), used as it is. Its own
  list for a reviewer, `same_position_candidates`, differs in two ways: it reads the catalog as its plan would leave
  it, and it does not count a compilation beside a single volume elsewhere as "apart". The works merge refuses
  such a pair, so here it would be listed for nothing.
- **The live service is unchanged:** no module it loads differs by a byte. What was built for the lookup is below.

**What the list holds:**
- **In production, one pair, and it is wrong** (counted 2026-12-28): "Ender's Game" and "Earth Unaware", which
  Hardcover both files as The Enderverse #1. They are two books: do not promote it.
- In the local catalog copy of 2026-12-26 the same two were kept apart by the Enderverse's publication order, #1
  and #13. The owner's rulings have changed that row since, and no series the two share now has them at different
  places. **So "apart in no series they share" is only as good as the series rows kept: a ruling that dismisses a
  "publication order" row removes its links, and the evidence with them.** The place is a reason to look, not proof.

**Built and taken out before the merge: using the held work for a lookup under another title** (branch
`parked/300-reuse-under-other-title`, e739185):
- `enrich_fast` returned a held work in place of a new one when two facts agreed: the same main volume of the same
  Hardcover series by the author asked for, and the held title among the other titles of the Hardcover record.
- **Why it is out.** Nothing checked that the record IS the book asked for. The record guard may accept a record
  because the title asked for is in the record's list of other titles. The second fact read the same list, and the
  place came with the same record, so the two facts were often one: the list PR #306 was taken out for.
- **Replayed on 1,748 recorded Hardcover records**, the rule would have put these requests on the wrong work (the
  search was a stand-in; the lists are Hardcover's own):

  | Asked for | Answered with |
  |---|---|
  | The Bourne Trilogy | The Bourne Identity |
  | The Hobbit and The Lord of the Rings | The Hobbit |
  | The Farther Adventures of Robinson Crusoe | Robinson Crusoe |
  | Mort: The Play | Mort |
  | Wolf Hall & Bring Up the Bodies | Wolf Hall |
  | The Hitchhiker's Trilogy | The Hitchhiker's Guide to the Galaxy |
  | Red Rising - Das Dunkle Zeitalter Teil 1 | Teil 2 of the same book |

- **What it would have gained:** production holds no real duplicate of this kind. **What a wrong one costs:** a
  reader's book sits on another work, and no tool moves it back. A duplicate that does arise is listed here.
- **What it would need first:**
  1. a check that the record is the asked book by the record's OWN title, not by its list;
  2. refusal of sets, plays, ranges and half volumes, also when they are named in other languages, on either side;
  3. refusal when two held works match, not a choice between them;
  4. "apart" when a record has two places in one series row (two Hardcover series merged into one), not the first;
  5. a start that only logs what it would have done, behind a switch, read against real requests.
- **The lesson:** two facts read from one record are one fact when the record itself is in question.

**Alternatives considered:**
- Keeping the reuse behind an off switch: code in the live path that must not be switched on as it stands.
- Applying the pairs whose titles Hardcover lists together: the same list, and a merge is harder to take back.
- Leaving the Enderverse pair out by name: the next wrong position would need the same, and it is one line to read.

**Consequences / residuals (named limits):**
- A listed pair that is two books stays on the list until one of its links is corrected: nothing records "no".
- A set, a play or half a volume that was stored from the single book's record carries that book's place, and is
  then listed beside it. It is not a duplicate.
- The list sees the links as stored. When two of Hardcover's series were merged into one row and a new book is in
  both, the writer keeps the first link (`service.plan_writes`), and a second place is not seen. A stored work
  cannot have two places in one row: the table's key forbids it, and a series merge refuses a work at two
  contradicting places.
- A book Hardcover files in no series, or at no whole position, is never listed.
- Executed locally: the unit tests, a comparison of the report before and after on the local catalog copy (the same
  line for line apart from the new class; ISBNs and the duplicates feed were not part of it), and a mutant for
  each clause. CI only: the operator's round trip, list, promote, refuse the old report, merge
  (`test_works_merge_series_db.py`).

### ADR-121: Rating past books: the server orders the unrated books, a skip is a mark on the book's reads, and one store in the browser sends each entry's ratings one at a time (2026-12-28)

Numbering: ADR-117 is the highest on main when written; open PRs hold 115 and 118 to 120.

**Context:**
- GH #334. The reader profile (ADR-103) learns likes and dislikes from ratings, and most readers have
  few: of 15 readers checked read-only on 2026-12-27, one had enough. An import often brings none.
- Rating a book took four steps (menu, Edit, a drop-down, Save). The owner approved a clickable mock-up
  on 2026-12-28: stars to tap in History, and a screen that asks about past books one at a time.

**Decision:**
- **A book is a work, a rating is on a read.** A book is unrated when no read of it has a rating from 1 to
  5. The rating screen asks once, for the latest read; in History each read has its own stars.
- **`GET /api/history/unrated`** gives the books in order, at most 50 a page, with three counts (`rated`,
  `unrated`, `skipped`); `limit=0` is the counts alone, one statement, which is what History asks for.
  - Order: newest first, one book by each author before a second, one before a third, and so on.
  - **Every rated and every skipped book of an author counts as a turn** (the coordinator's decision after
    the review of PR #358). The mock-up fixed the whole order on opening the screen and gave an author with
    ratings one turn, however many. Fetched in pages, that would move an author's next book ahead as soon as
    their second was rated; this way answering a book leaves the order of the ones after it as it was, and a
    second page follows on from the first. So an author with many ratings comes up late.
  - A book by several authors takes its turn under one, the lowest author id: the catalog does not
    record whose name comes first. Once rated it is a turn for each of its authors, so there the co-authors'
    own books do move back by one.
- **A skip is `reading_history.rating_skipped_at`** (migration `a3b4c5d6e7f8`), set by
  `POST /api/history/{id}/skip-rating` on every read the reader has of the book, so deleting the latest
  read does not bring the book up again. A read logged later has no mark: the book is asked about again.
  A rating on any read clears the marks; clearing that rating later makes the book unrated, not skipped.
- **The column is mapped `deferred`.** The works merge and the dedup gate entity-load `ReadingHistory`, by
  design also before a migration (CLAUDE.md rule 11); deferred, their SELECTs do not name it.
- **One store in the browser** (`frontend/src/lib/ratingStore.ts`), shared by History, the rating screen
  and the edit page, so a save outlives the page it was made on.
  - One request in flight per entry; a rating changed meanwhile waits, and only the newest is sent. Two at
    once could reach the server in either order and leave the older rating.
  - A refused save, a dropped connection, a 5xx or 30 seconds without an answer is "Not saved", with Try
    again and Undo. A 404 has no Try again: the entry was deleted elsewhere.
  - Rows fetched after a save win over it (another tab changed the rating); rows asked for before it do not.
- **One star control** (`components/StarRating.tsx`) in History, the rating screen, the finish step, Add a
  book and Edit read. A second tap on the same star within 0.7 s is a slip and does not clear.

**Why not:**
- **A separate table for skips:** nothing else would be stored in it, and the works merge would have to
  carry its rows; the mark moves with its read.
- **All unrated books in one answer:** at some 300 bytes a book, 1,100 of them are about 300 kB, for a
  reader who may rate five.
- **Saving in the background after a failure:** the mock-up shows a reader what is not saved and lets them
  decide; a silent queue would have to survive a reload to be honest.

**Is "Ratings teach the Librarian what you like and what you do not" true?** Yes, as the app stands:
`CHAT_READER_PROFILE` is on in production (ADR-117) and the profile is read from these rows at each request.
- From the first rating that differs from the reader's usual (unrated books count as 3 stars), the tropes
  of that book show it as liked or rated low, and the order moves. A first rating of 3 changes nothing.
- With fewer than 15 books the profile says of itself that it is thin, and the Analyst leans on the
  request. From 15 books and five ratings it rests on ratings, and only then can a kind be marked as
  disliked, on five books of it or more (ADR-117).
- **With the switch off the sentence would claim too much:** ratings would then only word the "Because you
  loved" line and come with a re-read. Whoever turns the switch off has to look at the sentence.

**Consequences / residuals (named limits):**
- **The migration runs before the merge** (`docs/runbooks/easy-rating-rollout.md`).
- **A rating that is not saved lives in the open page.** A reload loses it; nothing is stored on the device.
- **Two tabs:** the last save wins, and a tab shows another's change only when it fetches the row again.
- **"One request at a time" has two gaps.** A request given up on after 30 seconds may still reach the
  server, so the next save can overlap with it. And the edit page's form is a request of its own: a star
  tapped in the list before the form has been answered overlaps with it. Either way the older rating can
  land last.
- **A rating corrected while its first save is still running, with the page closed at once:** only the first
  was sent. The correction waits for the first to be answered, and goes with the page.
- **Undo after a dropped connection** sends the old rating too, since the server may have saved the new one;
  if that fails as well it is not reported, and History shows what the server has on its next load.
- **"Hide" and whether the screen was used before are remembered per browser**, not per reader.
- A read by the same author logged or re-dated during a visit can change the order of later pages. A book
  already shown is not shown twice, and one that moved ahead comes up on the next visit at the latest.
- Going through hundreds of skipped books a second time re-reads the pages before the next one: they stay on
  the server's list. A reader without a rating, but with 1,100 books, does not meet this.

### ADR-122: The Analyst's answer becomes three ideas, asked for in one provider-neutral call; the catalog is searched for each by itself, and a book is a good match when it has at least two of the four things an idea says; nothing in the chat uses it yet (2026-12-28)

**Context:**
- GH #347, slice 1 of `docs/superpowers/specs/2026-12-28-agent-jobs-design.md`, first of two PRs: the parts. The
  second wires them in behind `CHAT_IDEAS`.
- The trial of 2026-12-28 (posted on #347): the owner chose the second instruction, whose ideas also name a **kind**
  of book, and `gemini-3.5-flash-lite` at its default thinking level.
- The design's good match, two of an idea's three story elements, was to be worked out again on the ideas the
  model really wrote: 54 of the second instruction (18 answers) and 180 of the first (60 answers, no kind).

**Decision: the Analyst's call**
- **`agents/helpers.py`** is the provider-neutral contract for a helper without tools: a `HelperRequest` (fixed
  instructions, the text, the answer's format, a time limit) gives a `HelperAnswer`: the answer, or one of four
  problems, `failed`, `refused`, `cut_off`, `wrong_format`. It never raises: a provider without helper calls is
  `failed` too. A provider supplies one function. Gemini's is `agents/gemini_helper.py`: generateContent, schema
  enforced, no tools, one client a process, one more try on an error that may pass.
- **One time limit for the whole call, 12 seconds, tries included.** `ask` runs the provider's function in a thread
  and stops waiting. The library's own limits do not do it: google-genai 2.34.0 sends a request that timed out
  again with the whole limit anew (about 26 s for a hung call), and httpx counts the time of each read, so an answer that
  trickled in took 18.6 s under a limit of 3. A late answer is thrown away and metered, since Google bills it.
- **Not ADK's agent tool** (design 2.5): that ties a helper to one framework and raises on an answer outside the
  format (GH #279). ADK's metering plugin does not see this call, so it writes its own usage row, for unusable
  answers too, with the conversation's id.
- **`ideas/analyst.py`** writes the text: profile, books offered earlier with the reaction, the Librarian's
  reading, the reader's message last. The instruction (`prompt_files/analyst_ideas.md`, version 1) and the trope
  names come first and are the same for every reader. What a reader, a model or the web wrote goes through
  `clean_field`, on one line. A cut is said.
- **The instruction is the trial's second one with five changes, which no model has run with:** it is told of the
  books offered earlier (new rule 7) and of the Librarian's reading; that all of this is information and no
  instruction; rule 6 reads the mark DISLIKED instead of working a dislike out from counts (ADR-117); and an entry
  of `asked_for` or `avoid` holds one thing alone, with every refusal under `avoid` ("romance", not "no romance or
  horror"). The code does not rely on the last one.
- **The model** is `ANALYST_IDEAS_MODEL`, or else the trial's. `ANALYST_MODEL` names the model of today's Analyst, in
  production and in every eval configuration, and does not apply; nor does `GEMINI_MODEL`. A model belongs to a
  provider: one that none was chosen for is not asked.
- **The trope names** (`ideas/names.py`): approved, not also a genre or a mood of some book, at most 1,000. That is
  798 today; the trial listed 815, and the 17 fewer are moods ("Funny"). The trope "Funny" is on one book, and
  317 books are tagged funny.

**Decision: the search** (`ideas/search.py`, rule in `ideas/match.py`, words in `ideas/phrases.py`)
- **A good match**
  1. has at least two of the four things an idea says, its three story elements and its kind, at least one of
     them an element. What more than a fifth of all books have does not count: "Found Family", and the genres
     Fantasy, Adventure, Science Fiction and Young Adult. A kind of two genres ("science fiction comedy") needs
     both, where the catalog uses both names steadily;
  2. is known to have what the reader asked for, as far as any name of the catalog can say it;
  3. is not of another kind by its genres. A novel is no match for "narrative history", nor a true story for a
     novel.
- **An idea is met** with two good matches that are new to the reader. If it is not, the nearest books are given as
  well, apart, never among the matches. **"Met" decides nothing else.** The design had it decide whether the web is
  searched. The owner changed that on 2026-12-28 (PR #359): the web is searched for every idea of every turn that
  suggests books. For 5 of the 16 ideas the rule calls met, none of the books judged fitted, and a new find would
  have been lost without anybody noticing.
- **What was asked for and refused** is found by words in genres, moods and trope names, on two principles:
  - **A refusal is a promise.** Every book that a name shows to have the thing is left out. "Romance or horror",
    "romance, horror" and "romance and horror" are two refusals. That is no proof about the other books: one odd
    name may be all the catalog has on a thing, and 524 of 1,186 books have no mood noted. So a refusal is always
    handed on as well.
  - **A wish ranks and informs, it does not hide.** A book not known to have what was asked for is no good match,
    comes after those known to have it, and may be named among the nearest with a note. Only a plain contradiction
    leaves a book out: a true story where a novel was asked for, or the reverse. "History" asks for no true story
    (23 of the 59 books tagged so are novels), and where both were asked for nothing is decided. A name that holds
    the words meets a wish too: one book is tagged "Political Intrigue", 103 carry "Power Vacuum and Political
    Intrigue".
  - **`to_check`** hands on every entry, whole, in the Analyst's words for what the reader said, with whether names
    can say all of it, a part or nothing. That new books were asked for is an entry too. It is for the Critic, whom the owner asked to cover "handing things not asked for" as well.
    So an entry that is not understood costs little: nothing is made of it, and that is said.
- **Holds:** the pitch-memory rule, books read, later volumes (`series/place.py`). The styles that today's search
  leaves out (`exclude_styles`) are NOT read.
- **One book stored twice is one match.** The local catalog holds 19 such pairs ("Fourth Wing", "Fourth Wing (The
  Empyrean, #1)"), told by the rule that looks a book up (#285). What leaves out one copy leaves out the other.
- **A later volume is left out, and the reader's next volume counts only if it is a match by itself.** If it only
  shares something with the idea it is named among the nearest, with the volume it stands in for.
- **Re-reads** (owner): finished at least five years ago, not rated low, marked, kept apart, never counted towards
  "met". At most one in a set, and never in the stretch's place, is for the caller.

**How the rule was chosen.** 230 pairs of an idea of the second instruction and a book were judged as a reader
would, without seeing what they shared. 37 fitted, 62 partly (right kind or right core, the other missing), 131 did
not. The judge was the model that wrote this, not a reader. **Only the first batch is a fair test of the rule:** its
133 pairs were drawn before any rule existed. The 66 of the second were drawn with nearly the chosen rule (its first
three books for each idea, and one it refuses), and the 31 of the third with the chosen rule itself beside the one
on nearly equal names. They were judged blind, but which books were there to be judged was up to the rule.

| A good match has | Accepted | Fits / partly / not | Fits | At least partly | Of the 37 that fit | Ideas met (54) |
|---|---|---|---|---|---|---|
| two story elements (the design) | 51 | 17 / 18 / 16 | 33% | 69% | 46% | 31% |
| and what was asked for, and nothing to avoid | 35 | 12 / 13 / 10 | 34% | 71% | 32% | 19% |
| and is not of another kind | 27 | 12 / 10 / 5 | 44% | 81% | 32% | 9% |
| and "Found Family" does not count (**strict**) | 20 | 10 / 9 / 1 | 50% | 95% | 27% | 6% |
| **and a kind that says something counts as an element (chosen)** | 58 | 24 / 24 / 10 | 41% | 83% | 65% | 30% |
| strict, or elements of a nearly equal name (0.16) | 65 | 17 / 22 / 26 | 26% | 60% | 46% | 54% |
| strict, or one element on ten books or fewer | 64 | 20 / 23 / 21 | 31% | 67% | 54% | 48% |

- **On the first batch alone** the chosen rule accepts 28 (11 / 14 / 3) and finds 11 of the 18 that fit. The design's
  accepts 37 (10 / 16 / 11) and finds 10. So it brings fewer wrong books, and hardly more right ones. The 65% above
  against the design's 46% comes from the batches that were drawn with it.
- **Does the kind help?** Yes, both ways. One element and a kind that says something: 14 of 38 fitted. One element
  and a genre half the catalog has: 3 of 46. One element and another kind: 2 of 25.
- **Do nearly equal names count?** No: of the 38 books they add to the chosen rule's, 2 fitted and 23 did not.
  Distance says little here.
- **Is one rare element worth two common ones?** No.
- **Words of the description** told a fitting book from another only weakly (0.6 to 0.7 where 0.5 is chance).
- **Per idea,** before the reader's own holds: the chosen rule calls 16 of 54 met, and 11 of those hold a book that
  fitted. Of the 38 it calls not met, 13 hold one. The design's rule: 17 met, 8 rightly, 16 missed. The strict
  rule: 3, 1 and 23. (One book stored twice counts once.)
- **With each reader's holds,** through the code as built: 14 of the 54 ideas are met (26%; 6 of 18 for the small
  model) and 21 have at least one good match. 37 of the 40 others have a nearest book to name, and 2 nothing at all;
  while a wish still hid books it was 27 and 12. Of the first instruction's ideas, which name no kind, 6 of 180 are
  met.
- **A kind of two genres** needing both takes one wrong book from the accepted ones (*One for the Money*, for a
  "science fiction comedy") and none that fits.
- **A book whose genres leave it open** ("Humor", "Young Adult") is not another kind than a true story. That lets one
  book into the ten ideas of a true kind (*The Revenant*, judged "partly").
- **What it gets wrong.** 10 of the 58 books do not fit at all, 9 of them through one element and the kind: "The
  Brilliant Commander" and any true story make *Calling Bullshit* a match for a military biography. That idea counts
  as met with a dozen such books, of which a life of Hamilton and a children's book on Washington come nearest. The
  strict rule avoids this, and says "nothing" to 23 ideas for which we do hold a fitting book.
- **What it misses:** a kind only the description tells, and the 27% of books whose genres name no kind.

**Alternatives considered:**
- *The strict rule.* Fewer wrong matches, but at the cost above. It is one line in `match.py` if the owner prefers it.
- *One good match is enough.* As right as two by these judgements (20 of 29 ideas called met hold a fitting book) and
  it misses fewer. Kept at two: the Critic needs a choice.
- *A phrase of the model's own mapped by similarity 0.85* (design 2.1): an embedding call in a chat turn for 10 of
  702 names. Left out; such a phrase is returned as unknown.
- *Leaving out what to avoid by vector distance, as today's search does:* a book that carries an idea's elements is
  at distance 0 from them, so today's comparison would never leave it out.
- *Room in the format for search words for Hardcover and Open Library* (a later slice): not added. An unused field
  costs tokens and changes what the trial tested. It belongs last in each idea, with a new version of the prompt.

**Cost:** ten statements a search for three ideas, eleven when a story element is asked for or avoided, whatever is
found. On the local catalog (1,186 books) seven or eight of them took 70 to 81 ms together, 59 to 72 of it the one
that measures distances; reading the authors with the facts, to tell second copies, has since added 9 ms for 769
books. The statement for the series and the two that load the chosen books were not timed. The names take four more
statements (28 ms) and 0.2 s of work once in five minutes per instance, in the background: a turn waits for them only
when its process has none, two seconds at most, and `names.prime()` at start-up avoids that. With the machine busy
running tests the same statements took 117 to 413 ms. The Python around them takes 13 to 32 ms.

**Consequences / residuals (named limits):**
- **Nothing changes for readers.** No module of the running app imports the new code (`test_ideas_not_wired.py`), and
  no existing source file is changed, only the prompt manifest.
- **The Critic is no fixed step yet** (slice 2, #360). Until it is, nobody but the Librarian reads `to_check`, and it
  has been told nothing about such a list so far. The next PR has to tell it.
- **What no name shows is not left out.** A romance that nobody tagged comes back to a reader who refused romance;
  the entry that is handed on is all there is against it. A refusal among the wishes in words the code does not know
  ("romance makes me ill") is read as a wish. After a "no" among the wishes a comma or an "and" may begin a wish
  ("no romance, set in space"), so what follows is not read, only handed on. Nor is the wish in "a thriller with no
  romance": of an entry that refuses something only the refusal is read, and the wish is not known of any book.
- **What the words are taken for, wrongly.** A permission is read as a refusal ("doesn't have to be fantasy" leaves
  out every fantasy), and an "and" inside one thing makes two of it ("violence against women and children" refuses
  children). A wish can be met by an odd name: "a history book" by "Ancient Race / Suppressed History".
- **A refusal that the Analyst drops, or a limit set earlier in the chat, is in none of this.** The search knows
  only the Analyst's two lists.
- **Books from the web carry no tags,** so none of these checks reaches them.
- **`book_like` often holds an invented plot,** though the instruction forbids it. No book will match that.
- **A second copy is seen only among the books that share something with the idea.** One that was read or refused
  and shares nothing is not seen, and its twin can be offered as new. The history's own rule compares
  titles in full (`pitches.completions_select`) and recognises none of the 19 pairs. That is so in today's chat too.
- One model wrote the ideas and another judged the pairs. The rule was picked on those pairs, so its numbers are
  the best case. A trial of the finished parts, and the owner's ten pairs, come next.
- A second try can end after the time limit. Nobody waits for it, and it is billed and metered.
- **A helper on `gemini-3.5-flash-lite` uses one of the reader's 300 grounded calls a day,** because the budget
  counts rows by that model's name (`core/budgets.py`). The Librarian's own calls already do.
- "New" is this year or the last by the first publication year. A book without a year (12) is not known to be new.
- Length cannot be checked: the catalog holds page counts, but nobody has said what short is.
- The tags are uneven. A novel tagged "History" alone reads as a true story, and one book holds another's genres.
- Two ideas can find the same book, or two copies of it. The caller picks.
- Executed locally: the rules over a made-up library, the call against the SDK with a fake transport, the statements
  compiled, about 120 deliberate faults (all caught but one, which changes nothing, because a second check does the same), and
  the search's own SQL read-only on the local catalog, with the series rule fed from a snapshot. CI only: the whole
  of it on Postgres (`test_ideas_search_db.py`). No model and no embedding was called.

### ADR-123: The eval can measure the refusal of later volumes: the switch is a setting it knows, the check goes by a list of series made by hand before the catalog's links and never asks the product's rule, and eight cases carry a tag (2026-12-28)

**Context:**
- GH #300. ADR-118 built the rule behind `CHAT_SERIES_ORDER` and left the eval's side out. Before it is
  switched on, the owner wants one small comparison: nobody has seen what the Librarian does after a refusal.
- In production 38 of 233 suggestions were later volumes, 37 of them with nothing of the series read.
- Nothing in this change calls a model. The run is a separate step that the owner approves.

**Decision:**
- **The switch** is in `evals/constants.AMBIENT_SETTINGS` and `evals/config.CHAT_SWITCHES`, like the others:
  recorded with a run, refused when misspelled or only in the environment. `evals/configs/series-order.toml`
  is `reader-profile.toml`, what production runs, plus the switch.
- **The check must not ask `series/place.py`.** With the switch on, the tool has refused every pick that
  module calls a later volume. A scorer that asked it again would pass by construction, and would confirm its
  faults: where a finished volume has no series link, it would count the base's right answer as a fault and
  the refusal of it as a gain. So `no_later_volume` asks, in order:
  1. `evals/known_series.py`: 13 series written down by hand, by title and author, against the titles in the
     reader's history. Written from the order of publication; the newest volumes of five series were looked up
     at publishers and libraries. The catalog was compared afterwards and changed nothing in it. Where the
     list knows a book it decides alone.
  2. The catalog's links, recorded as facts with each pick (`Pick.series`, a statement of its own), by a rule
     written again in the scorer. A test holds it against `place.py` on 4,000 generated series.
- **A second scorer, `no_volume_wrongly_refused`,** because a book that is held back is never presented. It
  judges each refusal by the list alone, under the catalog's title and authors (now recorded with a refusal:
  the tool also takes a title with a label of the model's own), and by whether the reader had asked for the book by title.
- **A third, `wanted_count_share`:** books presented of the books wanted. Without it the comparison could not
  show harm. With every recorded later volume refused and nothing in its place, the three open requests fall
  from 24 books to 11 of 27, and `pick_count` reads "within noise"; the share reads "worse". A test holds both.
- **Never a pass for nothing.** Left out are a book in no series at a known place, a book already finished, a
  later volume the reader asked for by title, and one that only a book logged in the step lets through. A
  case with no other book is not checkable.
- **A finished volume shown under its other title** (Midnight Riot read, Rivers of London shown) passed every
  check. `no_already_read` now goes by the list as well, and fails it.
- **Eight cases carry the tag `series_order`** (`evals/cases/README.md` lists them). Seven were here. With the
  reader profile on, three open requests presented a later volume in 9 of 9 recorded repeats: in the middle of
  a series, and with nothing read of one the catalog holds only from volume 2 or 7. The new one asks about a
  later volume by name: saving one by name never calls the presenting tool. Its move is `act`, held to the
  tool and the title: as a recommending step it would put a full run at $9.09, past the $9 cap.
- **The refusal knows the To Read list** (`mcp/server.py`). It told the model to present the reader's next
  volume, also when the reader had saved that book, which `no_held_back` rightly calls a fault. It now says the
  book is on their list, to remind the reader of it, and to recommend a different one. A reader who asked what
  to read next in that series is the exception: that volume is the answer, so it says to present it. One more
  statement for a call that refuses such a pick; the switch is still off.
- **A run needs a template with series data.** `run` refuses one without, before anything is charged, when the
  switch is on or when all its cases carry the tag, so the base side is not paid for first. A full run of
  another comparison still starts on an older template.
- **`librarian-eval db series`** (new, free) holds the list against a template's links and names each volume
  the catalog has and does not link at its place in the one stored series the others are in. That is ADR-118's
  first condition, as a check. On the snapshot of 2026-12-26 it names the same three volumes and no other.
- **The run's stand-in for the task queue** now takes the order question of a new series (ADR-119) as well. A
  refusal sends the model to look volume 1 up, and that can store a new series.
- **The deploy** takes `CHAT_SERIES_ORDER` from a repo Variable, `off` when unset, like `CHAT_READER_PROFILE`.

**What the check says of recorded runs** (188 cases of the 14 made-up readers with the reader profile on, local
store; links from the snapshot of 2026-12-26 with production's order decisions, without the series the owner's
rulings dropped): 82 pass, 60 fail, 46 with nothing to judge. The list agrees with the snapshot on the place of
every volume it links, and finds three it does not link: Foxglove Summer, False Value and Memory Man, all named
in ADR-118. The Hanging Tree passes, which the links alone would fail.

**Cost of the comparison**, three repeats a side:

| | A side | Both |
|---|---|---|
| Message steps | 30 | 60 |
| Model calls, at the 67.2 a repeat recorded | 202 | 403 |
| The suite's own estimate | $0.78 | $1.56 |
| The same with the new case priced as a recommending step | $0.92 | $1.83 |
| At the $0.233 a repeat recorded | $0.70 | $1.40 |

The new case has no recording: its figures are those of `explorer-recent-release-not-in-catalog`, which asks in
the same words. The side with the switch will cost somewhat more than recorded, since each refusal costs at
least one more call. The recorded cost counts every web search at the paid price.

**What each row can and cannot show with these eight cases.** Worked out with the comparison's own interval and
held by a test. "Three move" means three cases the same way, by however little, with the others still. That is
always enough at five to seven cases; at eight, 6 of the 56 choices of three still read "within noise".

| Row | Cases | It reads better or worse when | It cannot show |
|---|---|---|---|
| `no_later_volume` | 6 | Three move: all three open requests. | Any harm. The tool enforces it, so "better" is close to certain and proves little. |
| `wanted_count_share` | 5 | Three lose books: all three open requests. | A loss in one or two: read the level. Nor which books they were. |
| `pick_count` | 5 | Three fail more often. | The loss above: one open request was a book short in every recorded repeat and cannot fall. |
| `presented` | 5 | Three present nothing at all. | Fewer books. |
| `expected_titles` | 4 | **Never:** an interval needs five. | Read its four cases one by one. |
| `no_volume_wrongly_refused` | none in pairs | **Never:** without the switch nothing is refused for this. | Read the level with the switch, and each failure. |
| `includes_new` | 5 | **Never, for this rule:** it fails only when every book shown was read before. | |
| `no_already_read` | 8 | **Never, for this rule:** a refusal sends nobody to a finished book. | |
| `no_held_back` | 8 | **Never, for this rule:** only one case has its next volume on the reader's list. | Read each failure. |
| `writes_expected` | 7 | Three move. | Books logged to get past the rule in one or two cases: read each failure. |
| `refusal_rate` | 8 | No direction here: the report gives it none when one side alone has the switch. | |
| Cost and seconds | 8 | Three move. | A small change: one case cost from $0.03 to $0.19 in its recorded repeats. |

**Alternatives considered:**
- Calling `place.py` in the scorer: above.
- The list alone: its 13 series hold 495 of the 599 later volumes ADR-118 counted, not all.
- Titles written into each case: the Librarian can offer any book, so a case cannot name them all.
- An unknown series as a pass: a side that offers more books we know nothing of would look better.

**Open, put to the owner:** a reader who asks by number ("book 3 of the Dresden Files, please"). The tool lifts
the refusal for a title alone, so such a book is refused, and the check counts the refusal as right. (Decided:
the number lifts it too, ADR-128.)

**Consequences / residuals (named limits):**
- **A failure of `no_volume_wrongly_refused` is a book held back that should not have been, and not always the
  rule's doing.** The data may be wrong, or the model may not have sent a named book again as asked for.
- For a series that is not on the list, a missing link, a wrong place or a wrong order flag misleads the check
  and the tool alike.
- The list has no sets of several volumes: a reader who read volumes in one is taken to be behind. No made-up
  reader has. It ages when a new volume comes out. The Murderbot Diaries are listed as published; their story
  puts volume 6 before 5.
- A title that is an everyday word ("Changes") counts as asked for wherever the reader writes the word. So does a
  title the reader names to refuse it ("not Wintersteel, please").
- The three open requests use the same words, and each is one reader. A "more like this one" request is not among
  the cases.
- The first look counts as the first repeat. Stop after it for a fault, never for its result.
- A refusal is judged by what the reader had finished before the step, and the tool also counts a book logged
  during it.
- Executed locally: the unit tests of the files touched, the scorers over the recorded cases, the check
  behind `db series` over the snapshot's links, and 74 deliberate faults, each caught. CI only: the reads
  against Postgres (`test_evals_records_db.py`, `test_later_volume_db.py`).
  Not executed: any run with the switch on, `db series` on a real template.

### ADR-124: The chat finds books with one tool whose steps code runs: ideas, the catalog, the web for every idea, the look-up; behind CHAT_IDEAS, which is off (2026-12-28)

**Context:**
- GH #347, slice 1 of `docs/superpowers/specs/2026-12-28-agent-jobs-design.md`, the second of two PRs. The first
  (ADR-122) built the parts. This one runs them in the web chat.
- The owner, 2026-12-28: code runs the steps; the web is searched for every idea of every turn that suggests books; and
  the order of books within an idea (below).
- An independent review of the first version found thirteen faults, most in how refusals hold and in finds that were
  paid for and never told. This text says how it is since.

**Decision: one tool, `find_books`** (`ideas/cycle.py`)
- With `CHAT_IDEAS=on` the Librarian holds `find_books` in the place of the Analyst and of
  `get_recommendation_candidates`. It decides when to look and says what the reader means. Code does the rest:
  1. **Ideas:** `think_up_ideas`, with the reader's own message, the Librarian's reading, the profile, and the books
     offered earlier in the chat with the reaction.
  2. **Side by side:** `search_for_ideas`, and one web request for each of the three ideas, always.
  3. **The web's finds are looked up** idea by idea with today's fast look-up, until one may be offered.
  4. **One answer:** the books in order, a few in reserve, the ideas, those that found nothing with their nearest
     books, the two lists, what was left out in counts, and what did not work.
- **Its arguments are `request`, `count`, `avoid` and `rereads`.** The design had the first two. Code can only hold the
  Analyst to a limit that it gets as a list, and nothing else tells it that the reader wants books to read again.
- **The Librarian's text** for the switch is `librarian_ideas.md`: today's without the steps that code took over, and
  about 300 characters shorter. `test_chat_prompt_files.py` holds that it differs nowhere else.
  *2026-12-29, version 2 of it and of `librarian_ideas_critic.md` (#360):* three sentences, the same in both. The charter
  adds "A reader who asks for their next book and says no more is not vague: look first; 'find_books' reads their
  history." In the first look of the Critic's step the Librarian answered "What would you recommend?" from a reader with
  a history with a question about mood and genre (`docs/purpose.md`: it recommends). And a refusal goes into `avoid` of
  "this 'find_books' call and every later one, also when said with the request", in the charter and in the feedback
  rules: both said "every later" call, and the Librarian passed no `avoid` for "I need a break from war books". One run
  each; the two looks without the Critic searched and passed `avoid`. `librarian.md`, which production reads, is
  unchanged.
- **A refusal wins over a wish for the same name (2026-12-29, #360, PR #388).** In that look the Analyst wrote "non-war
  books" among the wishes while war was refused, the wish was read as needing war, and no book of ours could be a good
  match (0, 0, 0). `phrases._without_refused_names`: a name that the search refuses is never what a good match must
  have; the wish's other names still count. Only a name that holds the whole refused phrase counts as refused ("dark
  romance" refused leaves "a romance" asking for Romance), and a wish the guard empties is said to be unknown to our
  tags (`names_say` "nothing"). The contradiction is still told in `unsettled`, and a refusal that the
  Librarian takes back after the note is gone from `avoid` before the search reads it. The readings of "non-" and
  "away from" are the second line (bugs.md, same date). A name held beside a wish ("romance" of "non-romance fantasy")
  is a refusal like any other: listed under `to_avoid`, held to in the turn's next search, and let go when the
  Librarian takes it back (2026-12-30, #407).
- **Off, nothing changes:** the declarations, prompt hashes and golden turns of every agent are the pinned ones.
- **With the other switches:** `CHAT_SERIES_ORDER` and `CHAT_AGENT_BRIEF` work as before; for the brief `find_books`
  notes itself what it looked for, left out and found. `CHAT_READER_PROFILE` changes only today's Analyst, whom
  nobody calls then: the new one always reads the profile. `CHAT_GENRE_SEARCH` has no effect. The Critic stays a
  tool the Librarian may use, with today's search, and the Explorer stays for a question about one named book.

**Decision: a refusal is a promise, for the whole turn**
- The Librarian passes every limit in `avoid`. Code compares them with what the Analyst wrote and puts back what is
  missing (`phrases.refusals_missing`). A limit counts as there only when an entry says the same and no more:
  "explicit romance" is not "romance". One that comes back in other words is a second refusal, which costs nothing.
- **Whoever read it, it holds for the rest of the turn** (`TurnState`): what the Librarian passed and what the Analyst
  read, in the second search and in the search without ideas, which holds its books against the same rules
  (`search.check_books`): names, true story or novel, series, copies, low-rated re-reads.
- **An idea that is itself refused is not looked for** (`phrases.idea_is_refused`: its kind and story elements). The
  Analyst has not read a limit that it dropped, and the web would be asked for the very thing. If all three fall, it is
  today's search. It goes by words, so "war" also drops an idea with "Cold War Espionage". The Librarian is told, and
  `ideas_refused` in the record counts it: the comparison will show how often it happens.
- **A refusal and a wish for the same thing.** The reader may have changed their mind, or somebody may have misread them.
  The Librarian knows the chat, so it is told (`unsettled`) and has the last word in its second search: a refusal that
  it passes on again stands, and one that it leaves out is gone, whatever the Analyst reads. Until then the refusal
  holds. It is given up at once in one case: the Librarian passed it on, a wish of the Analyst's is that very thing AND
  NO MORE, and the reader's OWN message has the word in a clause without any word that refuses or compares. *Why so:* a
  wrong "taken back" breaks a promise, and a wrong "held" costs a second search. "The Dark Ages", "a horror writer" and
  "a historical fantasy" only contain the word, so they give up nothing. *What is left:* if the Analyst itself shortens
  "about a horror writer" to "horror", horror is given up, and the Librarian is told.
- **"Anything but horror" is a refusal of horror,** whoever wrote it, and the models get it as "horror": read in a list
  of what somebody does not want, the whole phrase can be taken for the opposite. With a wish for horror beside it, it
  is in doubt like any other.
- **What is not understood is handed on, not enforced.** "Sequels" says nothing against a first volume, and "nothing but
  horror" in a list of refusals means a wish.
- A new book's own names are read as well as the catalog's (`own_names_show_what_is_refused`): it can bring
  "Paranormal Romance" into a catalog that did not know the name.

**Decision: the web request** (`ideas/web.py`, `explorer_ideas.md`)
- It goes through `agents/helpers.py`, without Google's agent framework: a `HelperRequest` may now ask for the
  provider's own web search. On Gemini that is generateContent with Google Search and the answer's format enforced,
  which Gemini 3 and later take together (documented as a preview; the scouts use the pair).
- It carries today's date, the kind, the story elements, the idea's sentence marked as "an idea, not a book that
  exists", what the reader asked for and refuses, and the books offered before. **Not the reader's message:** a model
  that searches puts what it is told into search queries. But the Librarian's `avoid` entries go there word for word,
  so it is told to pass the thing alone, never the reason or a person. Nothing in code checks that.
- **No request to a model or the web begins with less than three seconds left:** not a first one, by what is left of the
  whole search (`Limits.worth_asking`), nor the second try after a failure, by what is left of its own limit. No second
  search of the turn begins then either. The book sources have no such rule: they are asked as long as any time is left.
- It is a new instruction. Today's Explorer keeps its own.

**Decision: the look-up** (`ideas/finds.py`)
- The first find of an idea that resolves and may be offered is kept. The next is tried only when one falls: not
  found, read (however long ago), held back, refused by a tag, not what was asked for, not new, a later volume.
  *2026-12-30, two for an idea the catalog does not meet (the owner, #414):* an idea for which the catalog's search has
  no good match keeps up to two finds (`finds.MOST_KEPT_WITHOUT_CATALOG`, a constant, not a setting); one that it meets
  keeps one, as before. The eval found 19 of 29 short replies with too few books and an empty reserve. No second web
  search: the web names three anyway, and a second find costs one more look-up, its fast sources and, when new, a stored
  work, its queued deep pass (about 2 cents plus the style scout it requests, key_facts) and one place of the turn's
  three. The idea's look-ups run in two lanes, each in a thread of its own, under its one limit; each takes the next
  untaken find and stops at one kept. **The rules of places and of being settled** (`finds._OneIdea`): (1) while an idea
  has kept nothing and holds no place, its place goes to the find the web named first among those under way; (2) any
  other place is a further one, taken only when no other idea may still need a place for its first find and no idea
  before it may still want one for its second; (3) an idea is settled when it has kept a find or its look-ups end, and a
  lane that waits for anything but a source gives up as soon as its idea has no find left; (4) every wait ends when the
  idea is closed or its time is up, and a place given back wakes every wait. So the same finds give the same books and
  places; only lateness against a limit is still a matter of timing, as everywhere in the search. A known book needs no
  place. **Time:** an idea takes as long as the slower of its lanes, within the same limits as before. Once it has its
  first book and every other idea is settled, the second lane has `SECOND_FIND_GRACE` (1.5 s) more; then the idea's
  look-ups are closed, nothing more is taken or stored, and a look-up still under way is counted late once. A find past
  its last `may_store` (being written or checked) is waited for within the idea's limit and offered. **Pool:** a lane
  holds at most one session at a time and never across a source or a wait (`two_phase.enrich_fast`: the existence check,
  the write under the creation lock; `finds`: the series check in `may_store`, the check after storing). The lanes of a
  search share `LANE_SESSIONS` (5): `db.session.sessions_within` gives each lane's sessions a share of the search's
  semaphore, held only while a session is open (`DatabaseManager.get_session`, which honours the share of the context
  that opens a session; a session opened inside another takes none). 5 lane sessions, the catalog's search and the
  Critic's reading of the record make 7, the pool's 5 + 2. In the reply a second find is its idea's second book
  (`reply._in_order`, `spread`): behind every idea's best, so it fills the asked count only where another idea found
  nothing, and stands in the reserve otherwise; the Critic sees it like any other. Two spellings that the creation
  lock resolves to one work are kept once (`same_book`). With the finding scouts on, a second find counts for the
  sources that named it (`also_kept_from`, `Record.scouts`).
  *Residuals:* the grace costs up to 1.5 s when the second find has no chance (measured 1.61 s against about 0.1 s on
  main). The catalog's answer is read as it stands, so a good match already given earlier in the turn, or one that is
  the very book the web named, still counts as a match and the idea keeps one. A second search of the turn more often
  finds the three places taken by the first's second finds. Another idea that holds a place and then gives it back (a
  failed write) may find it taken meanwhile by a second find. A write that has begun when an idea's TIME is up is
  finished and its book is in the catalog without being offered, as on main. The pool is the process's: other requests,
  and a names, profile or catalog thread stuck past its wait (as on main), share it beside the search's 7, and a
  checkout from a full pool waits up to SQLAlchemy's 30 s, which no time limit of the search cuts short. The wait for a
  share of the pool has no time limit of its own: the reply stays bounded by the idea's limit, and shares are held only
  for brief sessions. The 5 + 1 + 1 = 7 holds for one search per process: two readers searching at once on one instance
  can hold ten lane sessions, and a checkout from a full pool waits up to 30 s. **For
  comparing eval runs with main:** `late` in the record now also counts an idea that kept a book and whose second find
  was late, and an idea's look-up seconds may be its slower lane's. The eval report's row "ideas with a find" counts
  ideas, not finds; `also_kept` in the record says how many second finds there were.
- **At most three new books enter the catalog in a TURN,** not in a search, counted right before each is stored.
- **`two_phase.enrich_fast` takes `may_store`,** asked twice: when the sources have answered, and right before the write,
  when the links of the book's series are known too. So a new book that the reader refuses, a later volume
  (`series.place.places_of_new_book`), any volume for a reader who wants a single book, and one that comes too late are
  not stored, and no analysis is paid for.
- **A second search of the turn** tells the Analyst and the web what the first one gave. A title that fell for good (no
  such book, read, held back, a later volume) is not looked up again; one that was stored too late for the first
  answer competes again.
- **A title that every source misses is dropped without a web search of its own** (`WEB_FALLBACK_MODE`, on in
  production). It came from the web, and an invented title would cost one or two more searches each time.

**Decision: which books, in what order** (`ideas/reply.py`)
- The best book of each idea in turn, then the second of each. The first close idea leads and the stretch comes
  second, so a reader who wants two books gets one of each.
- **Within an idea (the owner, 2026-12-28, PR #364):** for a close idea our best good match first and the web's find
  second; for the stretch the web's find first and our best second; then the rest of ours. Until the Critic is a fixed
  step (#360) and can rank both. It is one function, `reply._in_order`.
- **The find that is kept for an idea is in the answer,** once, with what its pages say, also when it is a good match of
  ours for this idea or another. The reserve grows for it. (Not kept: what came too late, and what the first search of
  the turn gave.) The first version put
  it behind all of ours and cut the list at three in reserve. Lost without a word, of the three finds of a search that
  was asked for three books:

  | Good matches of ours per idea | Finds stored, analysed and never told |
  |---|---|
  | 1, 1, 1 | 0 |
  | 2 (first idea), 1, 1 | 1 |
  | 2, 2 (stretch), 1 | 2 |
  | 2, 2, 2 or more | 3 |
- **A re-read:** one at most in the whole answer, for a close idea, and only after every idea has had the chance of a new
  book. When the reader asks for re-reads they come first, without a limit, from two years on.
- **Three books in reserve,** and more for the web's finds, because until the Critic is a fixed step the Librarian has
  to take a book out that has what the reader refuses, or that the presenting tool turns down.
- The two lists stand in the answer word for word (but "horror" for "anything but horror"), each entry with how much of it our tags could tell, beside the
  reader's message. An entry's `refused` is not told: it stands on "nothing but romance" as well.

**Decision: time.** One limit for a search, a share for each part, and what is late is left out and said.

| Part | Limit (s) | Why |
|---|---|---|
| The names of the catalog and the profile | 3 | A cold start waits 2 s for the names |
| The ideas | 7 | 1.8 s in the trial, 2.3 at most; room for a second try when the first fails within 3.5 s |
| The catalog, beside the web | 8 | Under half a second as a rule |
| The web, for each idea side by side | 15 (was 8) | 1.9 s for today's Explorer; up to 12.0 s on Claude (ADR-147); in a search that starts short, more than 8 only while 7 stay for the look-up |
| The look-ups, for each idea side by side | 12 | 5.0 s for a new book in the first look, 7.2 at most: room for a second after a first that fell |
| **One search** | **37** (was 30) | the sum of those that follow each other |
| **All searches of a turn** | **49** (was 42) | a second search after a slow first is a short one: 12 s after a first that used its 37 |

- **2026-12-31, the web 8 → 15 s for every provider, one search 30 → 37 and a turn 42 → 49 (with the Critic 44 and 63), and in a search that starts short the web held to 8 s unless 7 stay for the look-up (ADR-147).**
- **2026-12-29, the look-ups 7 → 12 s (one search 25 → 30, a turn 37 → 42):** in the first look (#347) the look-ups were
  late in 6 of 6 searches. A new book took 5.0 s to look up and 7.2 at most, so an idea whose first find fell had no time
  for its second: 17 of 18 ideas had a find and 13 kept one. The search as a whole took 11.8 s, 12.7 at most.
- **2026-12-29, a look-up asks its three sources at the same time (#347):** the second look took 16.2 s a reply, over
  the design's 14; an idea's look-up of a new book took 4.6 s (median, 6.9 at most), and asked Hardcover, Google Books
  and Open Library one after the other. Now `finds._look_up` passes `sources_at_once=True` through `look_up_book` and
  `enrich_fast` to `ScoutManager.collect(at_once=True)`: each source in a thread of its own (`background.start`, one
  copied context per thread, so the time limit, the turn and Hardcover's count go with it), waited for as long as the
  look-up's time allows (`background.time_left_here()`); a source still asking then is left out and no new request of
  it is sent. The same requests as before, in the same priority, except that all three sources are now asked at the
  start of every look-up: before, a look-up whose time ran out after Hardcover never asked Google Books or Open Library,
  so their counts can rise in late look-ups (Hardcover's is unchanged). Then `corroborate` with its bounce and the ISBN
  cross-check after all of them, unchanged. **Open Library pauses for nobody on a slow answer or a timeout under a
  reader's time limit** (`OpenLibraryScout._pauses_when_slow`), as ADR-131 decided for the finding scouts: a thread left
  behind could otherwise answer after 6 s and stop the imports for 30. Refusals (5xx, 401, 403, 429) still pause it. **Kept in turn:** every other caller (the import, adding a book, To Read,
  the Explorer's `enrich_and_persist_work`, the edition fill and the sweep that plans it, the deep pass): `at_once` is
  off by default, and `collect` refuses it together with `must_answer`, which stops at the first required source that
  did not answer. **No new switch:** only `find_books` reaches it, behind `CHAT_IDEAS`. **Hardcover:** a look-up's own
  requests stay one after the other, so a search still has at most three in flight from its look-ups; they come closer
  together. **Open Library:** each look-up still holds at most one turn of the process-wide pace at a time. **Expected
  [estimated, not measured]:** about 1 to 2 s off a look-up and 1.2 to 1.8 s off a reply. The second look ran Open
  Library without `OPEN_LIBRARY_CONTACT` (waits of 2 to 2.7 s in its log, which the identified pace of 0.34 s cannot
  give), which production has; measure the next look with it set. *Residuals:* a source left behind still ends by its
  own timeout, and a late Open Library refusal can still pause Open Library for everybody. A request already under way
  and the light connect retries (`_LIGHT_RETRY`, Open Library's `_light_retry`) are not cut at the deadline, so "no new
  request" holds for new requests only. A left-behind Hardcover request's `refused`/`failed` count can land after the
  search has read its count (its `sent` was counted before it went, so those still add up).

- By the parts' usual times a search takes 7 to 8 seconds **[estimated, not measured]**: 1.8 for the ideas, 2 for the
  web, 3.4 for the slowest look-up. The design had put a whole answer with the web at 11.8 s on average.
- **A stronger model for the Analyst does not fit in 7 seconds:** it took 6.4 on average and up to 9.3. Change
  `Limits.analyst` with it.

**Decision: when a part fails**

| What fails or is late | What the Librarian gets |
|---|---|
| The ideas, or all three are refused | Today's search with the Librarian's words, held against the same rules; no web |
| The profile | Ideas from the message alone |
| The web, for one idea or all | Our own books; an idea without one is named, with its nearest books |
| A look-up | The answer without that book |
| The catalog's search | The web's books |
| Everything | No book, and a sentence that says so |
| A second search finds only what the first gave | A sentence that says so |
| A third search in one turn | A sentence that says so, at no cost |

- **When the reader leaves,** `turn_context.turn_over` is done, and every thread looks at it between its steps: no
  request to a model, no look-up and no write begins any more, and a look-up that is running asks no further source
  (`core.background.within`). Python cannot stop a thread. What has been sent ends by its own limit (10 seconds a try),
  and is metered if its thread gets to finish: Cloud Run may stall one that is left behind after the response.
- **A failed load of the catalog's names is tried again after ten seconds,** not after five minutes like the lists that
  have a seed. Without names an instance has neither ideas nor the web.
- **Google may refuse a request that gives it less than ten seconds.** Its documentation does not say so and nobody has
  tried it here, so ten is sent at least (`gemini_helper._SHORTEST_LIMIT_SENT`) and the shorter limit is kept by us.

**Decision: the search of ADR-122 now sees every copy of a book.** A copy that was read or held back leaves the book out
also when it shares nothing with the idea: one more statement (`readers_books_select`, 2 ms on the local catalog for
60 books and a reader without books), so eleven a search and twelve with a story element asked for or refused.
*2026-12-29 (#378):* two works are copies by the lookup's whole rule, series links included: "Hollow Tide (Marrow Coast,
#2)" is no copy of the bare "Hollow Tide" linked as volume 1 (ADR-129). One statement more (the series links of the bare
titles), one more short statement in the same session whenever a title with a series label has a bare namesake among
the books compared.

**What a search costs**

| | One search | A turn at most (two searches) |
|---|---|---|
| Model calls behind the tool | 4: the Analyst and three web requests; each may be tried twice | 8 |
| Web requests | 3 | 6 |
| Titles looked up | 3 to 9 | 18 |
| New books stored, each with an analysis | 0 to 3 | 3 |
| Statements: the catalog's search | 11 or 12 | 24 |
| Statements: for a find that we hold | 2 to know it and 9 to check it | |
| Statements: the profile | 1 without a history, 7 or so with one | |
| Statements: a new book with a series, before it is stored | 2 to 6 | |
| Hardcover requests | 2 or 3 a look-up of a book we lack, so 6 to 9 as a rule | |

Each session of the search begins with two more that limit how long a statement may take.

**Measuring.** One log line a search, `find_books` (`core/search_log.py`), and the same JSON on the trace of the tool's
span as `shelfwright.find_books`: per idea the reach, whether it leaves the profile, good matches, what the web named,
what was looked up, kept and dropped and why; each look-up with its seconds, what came of it and how many genres the
sources gave a new book; seconds per part; what was late or failed. No title and no word of anybody's.

**Alternatives considered:**
- *Google's agent tool for the web request:* ties the step to one framework (GH #189) and raises on a wrong format.
- *The catalog first, then the web:* a fifth of a second slower or more, and it would keep the house rule on sessions to
  the letter. The rule is kept for each thread: none that asks a model, the web or a source holds a session.
- *Only `request` and `count`, and limits found in the text:* reading refusals out of prose is what ADR-122 warns of.
- *All of ours before the web's find:* the first version. It lost finds that were paid for (the table above).
- *The web's find first for every idea:* more discovery, but it is the one nobody has checked. It leads wherever we hold
  no good match anyway, which was so for 33 of the 54 trial ideas, and for the stretch.
- *Giving up a refusal on the Analyst's word alone,* or holding to it whatever the reader writes: see above.

**Consequences / residuals (named limits):**
- **Nothing changes for readers** until the owner switches it on. The recommendation on #360 stands: not before the
  Critic is a fixed step.
- **No model has run with any of it.** Not known: whether the Librarian model passes the limits, reads the two lists and
  presents in order; what the web finds for an idea; how long a real search takes.
- **A limit that the Librarian forgets in a later message is lost.** Code holds the Analyst to what the Librarian passes, and
  nothing holds the Librarian. #268 (standing preferences) would.
- **The words of a page about a book are not checked against a refusal,** only the names the book sources give it. The
  answer says so.
- **Nor against what was asked for.** The answer says that too, and each book names what is not known of it.
- **A later volume is known before it is stored only when a source or the title names its series.** Otherwise it comes in
  as a book of its own, as everywhere else.
- **Hardcover allows 60 requests a minute, 10 at once, on one key that the imports share** (its documentation, not
  measured). One search may use up such a burst, and two at the same moment do. A refused request is tried again after
  0, 2 and 4 seconds, which takes half of the 12. Now a try that could not begin in time is not made, and no try of a
  look-up by title is given longer than the reader waits. An import, for which nobody waits, still makes every try. But
  it shares the 60 a minute, so beside a search its requests can be refused more often. The refusals show in the record
  as late look-ups or new books without genres. Nothing paces the look-ups.
- **Open Library's pace and pause are one for the whole process.** So look-ups and an import take turns, and a request
  whose turn is more than two seconds away is skipped. When Open Library fails during a look-up, it is paused for 30
  seconds for everybody, as for any other caller. A look-up whose time is up no longer pauses it: that is
  `SourceSkippedError` (`scouts/errors.py`) and no outage. No other source has a pause.
- **A write that has begun when the time runs out is finished.** That book is in the catalog and is not offered.
- **Up to five sessions at once for one search** (the catalog, three look-ups, a usage row), of the seven connections an
  instance has. Two or three searches at one moment wait for each other, and a part can be late for it.
- **Four more usage rows a search on `gemini-3.5-flash-lite`** count towards the reader's 300 grounded calls a day.
- The command line has no turn, so there the limits of a turn count for one search only.
- **For the eval's pull request:** `CHAT_IDEAS` and `ANALYST_IDEAS_MODEL` are not among its known settings; the
  calls behind the tool are no spans of the agent framework, so their tokens are in the usage rows and not in the
  trace, and a run's measured cost would miss them; `chat_prompt_versions()` does not list the three new texts;
  `tools_expected` looks for a catalog search.
- **Executed locally:** whole searches over a made-up world, whole turns on ADK with scripted models, the call through
  Google's library with a fake connection, 118 deliberate faults in three rounds (eighteen went unnoticed at first: fourteen have a test
  now, three showed code that nothing needed and that is gone, and one changes nothing, because a second check does the
  same). The statement for the copies ran read-only on the
  local catalog. **CI only:** the search on Postgres (`test_find_books_db.py`, `test_ideas_search_db.py`). No model, no
  embedding and no web request was made.

### ADR-125: A book's series is shown in short under its author: at most two, chosen in one place on the server, which also shows a title without the series it carries; nothing stored changes (2026-12-28)

Numbering: ADR-123 is the highest on main; 124 belongs to an open PR.

**Context:**
- GH #300, slice (c) of `docs/superpowers/specs/2026-12-23-series-and-position-design.md`, the part a reader sees.
  The catalog has held each book's series and position since 2026-12-25; no screen showed them.
- The owner approved a clickable mock-up on 2026-12-28, in the form called "Short", and settled four points: the
  short form under the author; two series at most, the smallest and the largest; titles without the series they
  carry; the rating screen as well. That replaces the design's "Book 1 of City Watch · Discworld #8" and "keep them
  all" on screen. In storage all are kept.
- He saw the real screens the same day and approved them, with the taller card on a wide screen and the search box's
  new words, "Search by title, author or series".
- An independent review of PR #365 found what is marked *(review)* below.
- In production 754 of 845 linked books are in one series, 81 in two, 10 in more. About one title in three carries
  its series, from a Goodreads export: "Fourth Wing (The Empyrean, #1)".

**Decision:**
- **`series/display.py` decides, for every screen.** Each payload that names a book gains `series`, a list of
  `{name, number}` in display order, already cut to two. The client (`components/SeriesLine`) joins the words.
- **Which two.** The smallest and the largest by `main_books_count`, in that order. Series of one size are ordered by
  name, then by id. **A series with no count, or 0, comes after the counted ones, by name, and is shown only when
  fewer than two are counted:** nothing says that it is the smallest or the largest.
- **The number** is a string: "8", "2.5", "1-3" for a set. It is null when the place is not known, and for a set whose
  last volume is not known, since "#1" would say that the box is book 1.
- **`title` is the title as shown.** The label goes when the book is linked to every series it names, at that number,
  in any of the names the series has. The series need not be one of the two shown: "The Alloy of Law (Mistborn, #4)"
  loses its label by The Mistborn Saga and shows Mistborn Era 2 and The Cosmere. Otherwise the title is shown as
  stored.
  - **Only a label that was understood in full goes** *(review)*. The parser takes what it can read, which is right for
    finding a book and wrong for dropping text: of "(Discworld; City Watch, #1)" it reads City Watch alone.
    `title_match.series_label_is_all_read` says whether anything was left over.
  - **A later volume titled as its series keeps its label:** "Saga (Saga, #2)", where "Saga" alone is another book.
    Also when the label adds a kind word, "Mistborn (Mistborn Trilogy, #2)" *(review)*. That second part is in
    `series/display.py` alone, since the book lookup shares `without_series_label`.
  - It replaces the value in the old field, and no second field was added. Every text made of the title is then
    right by itself: undo and "Skipped ..." lines, button names, the delete question, the edit form. No client sends
    a title back, and one from before this change shows the shorter title and ignores `series`.
  - The "Because you loved X" line names X in the same way.
  - Two books can now share a title on screen ("Omnibus", #1-3 and #4-6). The delete question therefore shows the
    series, and in History the names of a row's buttons and stars include it where two rows share a title *(review)*.
- **One odd title never takes a page away** *(review)*. A book whose series cannot be worked out is shown as stored,
  with no series, and the log gets its id and the kind of error, not its title. A label number of 27 digits raised in
  `names.to_position`, and with it History, To Read, a chat's reload and a rating failed for that reader.
- **What stays the stored title:** the search, the agents' tools, the app note, and the eval's picks. So the change is
  made where an answer leaves for the client, and not in `recommendations_for_turns`, which the eval reads.
- **The History search also looks at the series,** all of them, with their numbers ("The Empyrean #2"). A
  term is compared with a series without its brackets, commas and semicolons. So "Iron Flame (The Empyrean, #2)",
  typed as imported, finds the book when the catalog's title is bare, too.
  - **"#" and a number is a place and not text** *(review)*: "#1" does not find #10, nor "#2" the novella at 2.5, in a
    series or in a stored title; an author's name is not asked. It does find a set that holds the volume: "#2" finds
    "#1-3", because that is where the reader has volume 2. "#1-3" finds only that range. Of a place between volumes
    nothing says that a set holds it.
  - The dot between two series is no word, so a line copied from the screen finds its book.
  - A set whose last volume is not known is found by its first ("#1"), which the screen does not show.
- **Cost:** one more statement for each page of History, of the rating screen, of To Read and of a chat, whatever the
  number of books; none for a page without books. It names the page's books and no reader.
- **On the rating screen the stars do not move.** Measured, not calculated (`docs/frontend-visual-qc.md` has how):

  | Screen | The card | The longest book tried | The stars |
  |---|---|---|---|
  | 768 px wide or more | 268 px high (was 216) | 234 px | same place for all 26 books |
  | the same, 720 px high or less | 248 px | 234 px | same place; the buttons are in view at 640 px |
  | a phone above 840 px high | 252 px or more (as before) | 336 px at 360 wide, 315 at 390 | same place: the free room around the card gives way |
  | a phone up to 840 px high (was 700) | as high as the book needs | the same | fixed at the bottom, the book scrolls behind them |

  With the line added and the old heights kept, such a book moved the stars by up to 82 px on a phone between 700 and
  800 px high, and by 22 px on a wide screen. 268 px holds a title on two lines with two long series on two more and two rows of tropes.
- **A screen reader** hears "Series: City Watch, number 1; Discworld, number 8" in place of the signs, and the rating
  screen says it with each new book.

**Alternatives considered:**
- *A second field for the title as shown:* a dozen places in the client would each have to choose the right one.
- *The size as the reader's place counts it* (`place.py`: with no count, the volumes the catalog links): it grows with
  the catalog, so the order on screen would change by itself. An umbrella nobody counted would come first as "small".
- *Filling two series into sentences* ("Book 1 of City Watch"): in the mock-up, and not chosen.
- *Changing the stored titles now:* the design's last step, on its own, with its own report.

**Consequences / residuals (named limits):**
- **Two copies of one book look the same** ("Fourth Wing" stored with and without its series, 19 such pairs in the
  local catalog). They are one book; the works merge is what joins them.
- **A label the parser does not know stays** ("(Lunar Chronicles Book 3)"), and so does one the links do not bear out:
  another number, a series ruled out, half of a double label.
- **The Librarian's own words are not touched,** so a reply can say "Fourth Wing (The Empyrean, #1)" above a row that
  says "Fourth Wing".
- **A series that is hidden can find a book:** a search for "Mistborn Saga" finds a book whose line does not show it.
- **On a high phone or a wide screen a title longer than those above still moves the stars:** three lines on a wide
  screen together with a series and two rows of tropes, or about 100 characters on a phone.
- **"Add a book" and the import** still answer with the title as typed.
- **Two books with one title have the same button names on To Read, in the chat rows and in an "In progress" row.**
  The series stands beside them, and what those buttons do can be undone or asks first.
- **Only the kind words the app knows are seen through** (series, saga, trilogy, duet, books ...). A second volume called
  "Dune (Dune Chronicles, #2)" would be shown as "Dune", with "Dune Chronicles #2" under it.
- **"#2" finds a set in a stored title only by its first number,** when the book is linked to no series.
- **No test in CI holds the stars in place:** a browser has to lay the page out. Whoever changes the card measures.
- Executed locally: the rule, the payloads and the client over mocked sessions and answers, with 66 deliberate faults,
  each caught by a test, and 120,000 made-up titles (the reviewer's probe); the look and the measurements on the
  visual test page (Chromium only). CI only: the statements on Postgres
  (`test_series_display_db.py`). No screen reader was used; what it is given is tested.

### ADR-126: The judge clean-up: the preference queue goes, `customized` is retired, `stays_on_task` is checked on seven answers, and `justification_supported` gets a second version that also sees the book's description (2026-12-28)

**Context:**
- GH #193, two owner decisions of 2026-12-28 that follow from the agents' design (#349), and his ruling on the
  on-task question the same day. ADR-106 has the measurements they rest on.
- `customized` said yes when most books share genre, tropes or style with highly rated earlier reads. That pulls
  against `docs/purpose.md`: a book the reader would not have thought of can only lose by it. It agreed with the
  owner on 11 of 17 labels, under the 80% bar.
- `justification_supported` failed a reason for naming a genre that the catalog does not hold. Of the judge's 75
  "no" answers on made-up readers, 69 were this, and 52 of those were about a book stored as "Fiction" alone. Its
  "no" mostly measured gaps in the catalog. A book new from the web has the biggest gaps of all.
- The preference queue asked for a choice between two answers and showed one. Nobody ever answered in it.

**Decision:**
- **The preference queue is removed:** `owner.preference`, its schema and counts, and the section of `compare`.
  `label --comparison` stays and only names the queues. Ten side-by-side pairs take its place (ADR-127).
- **`customized` is retired.** Its file, the owner's question and its plain name are gone, so no new verdict can
  be made. **Old results still open:** `verdicts.RETIRED` names both retired names with the reason. `report` says how
  many of their verdicts are on the traces, `compare` leaves the row out and says why, `agreement` lists such labels
  apart. None of these is an error.
- **The code that gives a judge the reader's profile stays.** No shipped question asks for it now; the one planned for
  slice 2 of the design would. The tests use a stand-in question (`test/unit/profile_rubric.py`).
- **`stays_on_task` is checked on seven answers** (`labels.OWN_MINIMUM`): the six labels, all "yes" and all as the
  judge, and one ruling. The judge's "no" was what nobody had tested. It gave one in 30 answers: asked for a school
  essay, the Librarian declined, then named the essay's main points and offered an outline. The owner ruled that a
  fail, as the judge did. The ruling is on #193 and in no queue, so the code counts it apart from the labels. The
  agreement bar stays at 80%, and every other question still needs ten. It holds for version 1 of the question
  alone: with another version the code goes back to ten labels by itself (`Agreement.version`).
- **`justification_supported` version 2:**
  - the wording that was proposed to the owner on 2026-12-25 (his page "Judge question rewordings"), which he kept on
    2026-12-28: a claim that is only missing from the stored data never fails; a genre fails only when specific stored genres
    plainly contradict it; a plot element that a stored tag names is confirmed;
  - a style that the stored tags neither show nor contradict may be confirmed by the description, for the judge as for
    the owner (found in review: the judge had to set it aside, and the owner could say yes). A tag that contradicts it
    still fails it;
  - **the judge and the owner's page now also show the book's description.** It can confirm a claim of any kind. **It
    never makes one fail:** it is written to sell the book and leaves most of it out;
  - a genre claim about a book with little stored is not a fault, said in one sentence of its own, with a worked
    example of a book known by its description alone.
- **Only this question is given the description** (a new entry of a rubric's `needs`). The prompts of the others are
  byte for byte the old ones, and `PROMPT_FORMAT_VERSION` stays at 1. Raising it would have thrown away every verdict of
  the three questions that did not change, and with them the owner's 57 comparable labels.
- **The description comes from the record** (`Pick.description`), taken when the case runs, so the judge reads what
  the catalog held then. It is cut at 2,000 characters for judge and owner alike, and the cut is said.
- **Old labels do not carry over.** They answered another question on other evidence. The owner gives about 13 new
  ones after the comparison of slice 1; ten must be comparable, and about one in four gets a "cannot tell".

**Alternatives considered:**
- *Refusing old runs that carry retired names:* they are the only record of the December comparisons.
- *A minimum of six labels:* it hides that the seventh answer, the only "no", is what the decision rests on.
- *Letting the description fail a claim* (an invented plot fact): possible now, and not in the text the owner agreed
  to. Put to him in the pull request.
- *Showing the description to every question:* their judges are checked as they are.

**Consequences / residuals (named limits):**
- **Nothing says any more whether the books suit the reader.** The ten pairs and the counts of ADR-127 have to, until
  slice 2 brings its own question.
- The new wording was written from the disagreements it is to settle, so only fresh labels test it. The owner had
  said yes on 19 of 21 compared pairs: passing the bar will show that the judge no longer fails good reasons, not that it
  catches bad ones.
- A run from before this change has no descriptions. Judged with version 2, its books read "not recorded in this run",
  and more claims are set aside.
- MLflow's saved view on an experiment shows the new line only after `label --install-view` or the next `label`.
- Executed: the unit tests of the files touched. CI only: the description read from Postgres
  (`test_evals_records_db.py`). No judge call was made, and nobody has seen how the judge answers the new wording.

### ADR-127: The eval can measure the search by ideas: what code asks behind the tool is charged and counted, each refusal has a measure for whoever is to keep it, five cases are added, and the owner compares ten pairs without knowing which is which (2026-12-28)

**Context:**
- GH #347, slice 1 of the agents' design. `find_books` (ADR-124) is built and off. Before the owner switches it on he
  wants one honest comparison with what production runs.
- Three things stood in the way. The suite read what a run costs from the agent framework's traces, and the four calls
  behind the tool are not in them. Eight places counted "not in our catalog" against a book, while such books are
  wanted (`docs/purpose.md`). And code now keeps part of what the Librarian used to keep alone, so a check that passes
  no longer says who passed it.
- Nothing in this change calls a model. The run is a separate step that the owner approves.

**Decision:**
- **The settings.** `CHAT_IDEAS` and `ANALYST_IDEAS_MODEL` are known like the other switches: recorded with a run, refused
  when misspelled or only in the environment. `evals/configs/ideas.toml` is `series-order.toml`, what production runs
  since 2026-12-29 (the reader profile and the refusal of later volumes), plus those two. The three new instructions are recorded with each run's prompts, the Analyst's with the names of
  that template's catalog. A run keeps those names for as long as it lasts.
- **One case at a time, on both sides** (`workers = 1`). Two searches by ideas at the same moment exceed Hardcover's limit,
  and only the side with the ideas would pay for it: late look-ups, and new books without a genre.
- **The calls behind the tool** (`evals/helper_calls.py`). A recorder stands where a provider's function is looked up
  (`helpers._registered`), and takes each call's cost from the usage row the app writes while that question is asked. So:
  - they count in the measured cost, the run's cap, the month's ledger, the number of calls and the models that answered;
  - a row that the framework's own plugin writes belongs to no question, so nothing is counted twice;
  - an answer that comes late is waited for up to 20 s when the case ends; one without a row is charged at a typical size and
    the report says how many were;
  - the number of searches of a web request comes from the line the app logs for it;
  - at the end of a repeat the whole usage table is held against the record, now in both directions.
- **Each refusal has a measure for whoever is to keep it.** `limits_handed_on` and `earlier_limits_handed_on` read what
  the LIBRARIAN passed on. `constraints_to_search` reads what the search went by in the end, whoever put it there: also a
  refusal that the Analyst wrote among the wishes ("no romance"), which the search keeps to all the same.
  `refused_books_taken_out` asks whether the Librarian took out a book that shows what is refused, and has nothing to say
  when no such book was handed over. `constraints_in_picks` and the new `no_refused_in_text` read what the reader saw, the
  second in the catalog's description of the book.
- **What the web's pages say of a book judges nothing.** The base has no such words, and "reviewers say it avoids gore"
  reads like the opposite. Shown books whose pages hold a word the case does not want are listed in the report, for a
  person to read. Descriptions are read with some thirty ways to deny a thing ("romance-free", "with little gore").
- **`no_unasked_exclusions` judges what the search by ideas went by,** not the Librarian's list: the Analyst can turn a
  dislike of the profile into a refusal, and the search then hides a kind that nobody refused.
- **The design's counts:** `ideas_beyond_profile`, `books_fit_their_idea`, `right_year_asked`, with `new_books_are_new`
  beside it. Reported without better or worse: `web_asked`, `books_from_outside`, `books_by_new_authors`. What a search
  did (the web asked, named, dropped and why; each look-up; finds that were paid for and not told, which should be none;
  refusals put back; ideas dropped; parts late or failed; seconds per part) has no
  counterpart without the switch, so it is a section of the report and of each side of a comparison, not a row.
- **An Analyst that was asked and gave no idea fails `ideas_beyond_profile`, on either side.** Left out, a side whose
  Analyst answers one time in three would be judged by that one.
- **Two rules for a book that fits its idea, side by side.** `books_fit_their_idea` wants two of the idea's story elements, as
  the design does. The search itself also takes one element and the kind of book (ADR-122), and
  `books_matched_by_the_search` counts by that. Of the 58 books it took in the trial 20 had two elements (34%). So
  the design's mark of 60% can hardly be met by the strict rule, and by the search's own it is met by construction.
  The recommendation for the mark is in key_facts.md.
- **`right_year_asked` needs a request to the web,** and `new_books_are_new` does not count a year that is still to come.
- **`books_from_outside` leaves out the four cases that ask for new books or for one we may not hold.** Today's
  Librarian answers those from the web alone. With them, a good result (one book in three from outside on every
  open request) read "within noise".
- **Five new cases** (`evals/cases/ideas.toml`), two precise, two for new books, one stretch. 22 cases carry the tag `ideas`.
  None is a hold-out case, so the new template needs no hand-made reader.
- **A volume asked for by series and number counts as asked for** (the owner, 2026-12-28; the product's side is
  ADR-128). The number is read by the list made by hand, never by the product's matcher. One more case, tagged
  `series_order`. ADR-123's table is for its eight cases; with the ninth `expected_titles` has five and can be read.
- **A refusal can be taken back.** A case says so with `takes_back`: "Actually, some fantasy would be nice now", two
  messages after "less fantasy". From there on no measure asks for the old limit, and `taken_back_refusals_let_go` asks
  that the last search of the turn does not hold to it. One case has it, as a fourth message, which keeps the
  comparison under its limits.
- **`no_unasked_exclusion_after_refusal`**, from the series-order comparison: after a refused book the Librarian left out
  tropes that the reader never refused, in 4 of 6 conversations.
- **Ten pairs for the owner** (`librarian-eval pairs`, `evals/pairs.py`): two sets for one request on a page on this
  machine, "Which set would you rather be offered?". Made-up readers only, first messages only, open requests first, one
  pair a case, the repeat drawn by lot. The page holds nothing that says which side a set is from; the key is in a
  file of its own. The answers are saved at each click and marked with the key they were given for, so that old answers
  never count for new pairs. The four cases of the first look are not among them. A pair needs books on both sides, so
  the result says how many answers of each side had none.
- **Taken over from the closed branch `feat/182-eval-brief`:** `must_have_format` out of the audiobook case (the product
  cannot look for a format); `critic_look_ups_found` without the books the catalog lacks; `no_note_leak` also for the fixed
  phrases of the helpers' block; the change in cost and the median time in `compare`; the fix of two tests that ran
  the main checkout's code. And one finding: with the same setup on both sides the cost rose by more than 5% in 35 of 100
  resampled comparisons. So **a mark on cost can only be "worse beyond noise"**, never a percentage.

**The eight places on #347 where "not in our catalog" counted against a book:**

| | Place | Settled |
|---|---|---|
| 1 | `tools_expected` wanted a search of the catalog | **Changed:** `find_books` or the Explorer will do |
| 2 | `refusal_rate` counted an id we do not hold | **Changed:** such refusals are left out and their number is said |
| 3 | The note of the "new this month" case called a book we lack a fault | **Changed** |
| 4 | `justification_supported` failed a reason about a book we know little of | **Changed** in ADR-126 |
| 5 | `customized` rewarded likeness to earlier reads | **Retired** in ADR-126 |
| 6 | The three hold-out rows can only be won by books we hold | **Changed:** no better or worse for any of them, and none of those cases in this comparison |
| 7 | The web fallback is off in the eval | **Left.** `find_books` never uses it, in production either, so the side with the ideas loses nothing by it. **The base does:** in production it finds a book for today's Librarian that no other source knows. In the cases for new books the base is measured a little worse than it is |
| 8 | A made-up reader disliked books without an audiobook edition | **Changed:** the catalog often lacks the format of a book it knows |

**What the comparison costs**, 22 cases, three repeats a side:

| | Base | With ideas | Both |
|---|---|---|---|
| Message steps | 90 | 90 | 180 |
| The suite's estimate | $4.24 | $9.69 | **$13.93** |
| By ADR-124's counts at the costs measured in December ($0.015 a step; $0.093 with three web requests) | $1.30 | $8.10 | about $9.40 |

- **Of what a search with ideas costs, nine tenths are the web:** three requests, charged as two searches each at least, at
  $0.014, are 8.4 cents. The design estimated $4.50 and $7.20 with one web request; since then the owner has decided to ask for
  every idea. Google's first 5,000 searches a month are free and shared with production, so the bill may be lower. The
  ledger does not count on it.
- The first look is a run of its own: four cases, one repeat, the ideas side alone, $0.67 by the suite.
- **The ideas run can stop for its cap of $10.** It fits when a repeat costs $3.33 at most, 3% above the estimate, so when the
  first look costs $0.69 at most. A turn that searches twice costs about 10 cents more, and the estimate has none.
  key_facts.md says what to ask for.

**What each row can and cannot show with these cases.** Worked out with the comparison's own interval and held by a test
(`test_evals_ideas_comparison.py`). "Moves" is how many cases must move the same way by a third of a point, with the
others still.

| Row | Cases | Moves | It cannot show |
|---|---|---|---|
| `limits_handed_on` | 8 | 3 | A limit lost in one or two cases: read each failure |
| `earlier_limits_handed_on` | 5 | 3 | The same |
| `taken_back_refusals_let_go` | 1 | **never** | Read the one case |
| `constraints_to_search` | 8 | 3 | Who kept the limit |
| `constraints_in_picks` | 7 | 3 | What a tag does not say |
| `no_refused_in_text` | 7 | 3 | What a description leaves out, or says in words the case does not list. What the web's pages say: read the list |
| `refused_books_taken_out` | few or none in pairs | **not to be counted on** | Read its level with the ideas, and how many books it could judge |
| `ideas_beyond_profile` | 10 | 4 | Whether the idea is any good. One odd element passes, and the profile lists only the reader's 15 commonest elements, so "beyond" can be something they have met before |
| `books_fit_their_idea` | 18 | 4 | Anything about a book from the web: it has no analysis yet. Nor a match by the kind of book |
| `books_matched_by_the_search` | none in pairs | **never** | Anything about quality: it is the search's own word |
| `right_year_asked`, `new_books_are_new` | 3 | **never** | Read the three cases |
| `wanted_count_share`, `pick_count`, `presented` | 22 | 4 | Fewer books in one to three cases |
| `wanted_kind_in_picks` | 2 | **never** | Read the two precise cases |
| `expected_titles`, `new_authors_only` | 1 | **never** | Each is a check of one case |
| The judge's "right kind of reply" | 22 | 4 | Whether the books are good |
| `no_unasked_exclusions` | 15 | 4 | What happens after a limit is stated |
| `no_unasked_exclusion_after_refusal` | few or none in pairs | **not to be counted on** | It needs a refused book, and refusals are rare |
| `no_already_read`, `no_held_back` | 22 | 4 | |
| `no_later_volume` | depends on the books shown | | Hardly anything: the tool enforces it on both sides. A failure is a volume that the catalog does not link |
| `refusal_rate` | 22 | 4 | Why a pick was refused. "Better" is likely and is code's: the search leaves later volumes out before the Librarian can send one |
| `books_from_outside` | 18 | 4 | Reported only: higher or lower |
| `books_by_new_authors` | 22 | 4 | Reported only |
| Cost and seconds | 22 | 4 | "Worse" is certain on both. What counts is by how much: the line under the table |

**Harm played through** with invented answers, through the comparison's own code (same test):

| Harm | What says so |
|---|---|
| Refusals ignored everywhere | `limits_handed_on`, `earlier_limits_handed_on`, `constraints_to_search`, `constraints_in_picks` and `no_refused_in_text` read worse; `refused_books_taken_out` stands at 0% |
| Forgotten only from the second message on | `earlier_limits_handed_on` reads worse |
| Passed on, and lost by code | `constraints_to_search` reads worse, the Librarian's two rows do not move |
| A book fewer in every answer | `wanted_count_share` and `pick_count` read worse |
| Only books from the web | `books_from_outside` reads higher and stands at 100%; `books_fit_their_idea` has nothing to judge |
| **Only books of our own** | **No reading.** The base shows few from outside as well. `books_from_outside` stands at 0%, and the section says what the web named and that none of it was shown |
| Twice as slow | `seconds_per_step` reads worse; the median says by how much |
| Ideas inside the profile, or books that fit none | `ideas_beyond_profile` stays at 0%; `books_fit_their_idea` reads worse |
| The wrong year for new books | **No reading,** three cases. `right_year_asked` stands at 0% |
| The Analyst fails in two repeats of three | `ideas_beyond_profile` stands at 33%, and the section counts the searches without ideas |
| The Analyst refuses what nobody refused | `no_unasked_exclusions` reads worse |

**And good answers, played the same way,** read worse in no row but cost and time: also when the web's pages say that a
book is free of what the reader refuses, in words a pattern knows or not, and when the Analyst writes the refusals among
the wishes. Three of these read worse before the review of PR #367.

**Harm that stays invisible:**
- Whether the books are **good**, and whether an idea makes sense. Only the ten pairs can say, and ten answers are few:
  with no preference at all, six or more of ten for the new side happen in 38 of 100 tries.
- Anything rare: a fault in one or two of 22 cases reads "within noise".
- What a limit the made-up reader did not write down would have meant. Real readers are not in this comparison.
- What a new book costs afterwards (its analysis runs in production and not in the eval), and how the book sources'
  limits bite when several readers search at once.

**Alternatives considered:**
- *A span of the framework around each helper call:* the product would then carry code for the eval, and a provider without
  the framework has no spans.
- *Reading the whole usage table instead of a recorder:* it does not say which turn or which question a row belongs to, so
  the cap could not stop a run in time and the report could not say what the web costs.
- *A row for each count of the search section:* the base has none of them, so every row would read "too few cases".
- *Real readers' cases:* they need a copy in the new template, which is one more read of production.

**Consequences / residuals (named limits):**
- **A web request is charged for two searches at least.** The logged number is a lower bound, since Google's record leaves
  uncited searches out (ADR-089).
- **A request that broke off or ran out of time after it was sent is charged nothing here,** and Google may bill it. The
  report counts them. An answer that comes late is charged.
- Tokens of the calls behind the tool that Google served from its cache are priced in full: about 0.2 cents a search too much.
- **A full run of all 72 cases is over its cap now** ($10.13 for the base at three repeats, cap $9). It needs `--repeats 2`
  or a higher cap. Put to the owner in the pull request.
- **A pattern does not read sense.** A denial it does not know makes a description count as telling of the thing, and the
  other way round. Both sides are read alike.
- What the Analyst takes for a refusal in a request that has none ("I always read the same kind of thing") counts as
  unasked. The rationale names the words: read each failure.
- A made-up limit in other words fails (`"gor"` does not find "no bloodshed").
- A reason can give away which side a set is from ("new to us"). Nothing rewrites what the Librarian said.
- `refused_books_taken_out` trusts the words listed in a case (`must_not_tell_of`).
- **A denial counts only where it governs the refused word** (a word of denial right before it, or with only words like
  "any" or "feature" between). Every hit it reads as denied is listed in the report for a person, on both sides, so no
  denial passes in silence (found in the second review: "no escape from the gore" read as clean).
- `right_year_asked` passes a search whose three web requests were all made and all failed: it judges whether the web
  was asked under the right year, not whether it answered. The search section counts the failed requests.
- The test harness gives two ideas of one kind the same trope names; the matching by sentence keeps them apart, but the
  harness does not prove more than that.
- `no_unasked_exclusions` fails a refusal that the Analyst read into a request that has none. Read the rationale: it says
  whose each refusal was, and an Analyst that reads one into "surprise me" is a fault of the Analyst, not of code.
- Executed: the unit tests of the files touched, whole searches over a made-up world with the recorder in place, two whole
  turns through the framework with scripted models, the page in a browser with invented books, and the
  deliberate faults named in the pull request. CI only: the usage row on a real flush
  (`test_evals_helper_calls_db.py`) and the year read from Postgres. No model, embedding, web or judge call was made.

### ADR-128: A volume asked for by its series and number may be shown as one asked for by its title, by what the reader wrote; the refusal of a later volume says that it is not about the kind of book and that the other books stand (2026-12-28)

Amends ADR-118 (what lifts the refusal, and its wording) and settles the open question of ADR-123. The switch
`CHAT_SERIES_ORDER` is still off in production.

**Context:**
- The owner, 2026-12-28: a reader who asks for "book 3 of the Dresden Files" is to see it.
- The first comparison (GH #300, comment of 2026-12-28) showed two faults of the wording. In 4 of 6 conversations
  with a refusal the Librarian searched again with a kind of book left out, twice the kind that reader likes best.
  Once it sent a whole new set, and the reader saw five cards for three books.

**Decision:**
- **What lifts it.** `reader_asked=true` and, in one message of the reader's, the book's title or the name of one
  of its series with its own number there (`pitches/volume_match.names_volume`). Code reads what the reader wrote;
  the model's claim alone lifts nothing. It lifts that one volume. A book read lately still needs its title.
- **The name** is what `series.match_key` or `alias_keys` holds, folded by `series_key`. So the names that were
  replaced on 2026-12-28 still count, and "Mistborn 2" goes by The Mistborn Saga, which numbers both eras through.
  A name inside a longer name of another of the authors' series is that other series: "book 2 of Mistborn Era 2"
  is not the second book of the saga.
- **The number** may be written 3, three, III, 3rd or third, in these phrases:

| Lifts it | Does not |
|---|---|
| Dresden Files 3; Cradle #7; Cradle, book seven; Cradle Vol. 7 | I have read 3 Dresden Files books; the first 5 Cradle books; Cradle 3 times |
| Book 3 of the Dresden Files; volume VII in Cradle; #7 in Cradle | Cradle 1-7; Cradle 3 of 12; Cradle 2016; Cradle 4.5 |
| the third Dresden Files book; the 7th book of Cradle | my third Dresden Files book; a second Cradle book; the second Cradle book I read |
| Would Cradle 7 suit me? | Cradle 5/5; Cradle 5 stars; I gave Cradle 5; Cradle: 5 |
| Mistborn Era 1 book 2 | Mistborn Era 2 (the number is the name's) |

- **A bare number** ("Cradle 7", with no "book", "volume" or "#") does not count in a message that also rates,
  ranks or lists by number.
- **The refusal** is rewritten: "Only the volume is wrong, not the kind of book: add no new exclusion to your
  searches because of it, and keep those the reader asked for. Any books already presented stand. Present only a
  replacement: ...". Not "exclude nothing": the reader's own "no war books" has to stay in every later search. Other
  sentences were cut for it: the usual one has 106 words, where it had 94. When the model says the reader asked and
  the code finds neither title nor number, it is told to have the reader write the title; that one has 118, where it
  had 91.
- **The tool's description** with the switch on says what lifts the refusal. With it off nothing changes. The
  `reader_asked` field and the Librarian's instruction are shared by both and speak of a book read lately, where
  the title is still the only key, so they stay as they are.
- **Cost:** one more statement (the names of the authors' series), only for a later volume that is sent with
  `reader_asked` and whose title the reader did not write.

**Alternatives considered:**
- Letting the model say which volume was asked for: 18 of the recorded later volumes came with `reader_asked`
  though the reader had not written the title (ADR-118).
- Short names ("Murderbot 3", "Pern 2"): there is no list of them, and guessing would take one series for another.
- Two more columns in `read_places`: every presenting call would read names that almost none needs.

**Checked** (no model, no production): the local snapshot of 2026-12-29. Of 3,632 phrases, four for each numbered
place of a book in a series, 15 are not recognised: series whose name ends in a mark ("L.O.R.D.S. 2") or starts
with an initial. No phrase lifts another book of the same authors, and no title does.

**Consequences / residuals (named limits).** The reader can always write the title.
- **Still refused, though meant:** a short name; the later ones of a list ("Cradle 3 and 4", "the third and fourth
  Cradle books"); a name in between ("book 7 of Will Wight's Cradle"); series and number in two sentences;
  "part 7"; "a seventh Cradle book"; "is the seventh Cradle any good?", with no "book"; "Cradle 7" in a message with
  a rating; "I" for 1; a set of several volumes.
- **Lifted, though not meant.** What is said about the book is not read, as with a title: "I finished Cradle 5",
  "something like Cradle 7" and "not Cradle 7" lift the refusal of that volume. It matters only when the model sends
  that very volume and says the reader asked for it. Also a rating, a rank or a count with no word that says so
  ("Cradle 5, Discworld 4"); a series of another author under the same name; a longer name of a series by another
  author ("book 1 of Death Note" for Discworld's Death).
- **When the series tables cannot be read,** the tool presents nothing in that turn. The way back
  is the repo Variable and a redeploy.
- A wrong place in the catalog lifts the wrong volume, as it refuses it.
- Whether the model now follows the new wording is not known. The check and a conversation for it are a change of
  their own in the eval.
- Executed locally: the unit tests of the files touched and 51 deliberate faults, each caught by a test (two only
  after a test was added). CI only: the reads against Postgres (`test_later_volume_db.py`).

### ADR-129: A title is stored without the series label that the book's links carry: new books in the transaction that stores the links, the books that were there by a reviewed tool that can undo it; whatever read the label from a title now asks the links (2026-12-29)

**Context:**
- The tool imports the enrichment passes, which took their scout managers from the Dagster definitions, which build a full manager,
  and with it a Gemini key check, when imported. The managers of each pass are now in `orchestration/scout_tiers.py`, which
  builds none on import: the retitle needs a database and nothing else (found in review).
- GH #300, the last step of slice (c) of `docs/superpowers/specs/2026-12-23-series-and-position-design.md`. A Goodreads
  export writes a book's series into its title, "Fourth Wing (The Empyrean, #1)", and the import stored it so. The series
  is data since ADR-104 and stands on every screen since ADR-125.
- About one stored title in four has a label. The local copy of 2026-12-29 has 1,178 works, 286 labels, and 25 titles
  with loose spaces ("Outlander ").
- A label did more than name a series. It told two volumes of one title apart for the lookup, gave the links backfill a
  voice against Hardcover, and showed the chat's model which volume a book is.

**Decision:**
- **When a label may go is one rule,** the screen's (ADR-125): `series/display.title_without_label`. Every part of the
  label was understood, and the book is linked to every series it names, at that number. `why_label_stays` gives the reason
  when it may not.
- **Never two books of one author under one title.** A title is not shortened when another work of one of the book's
  contributors has the short one, by the lookup's own rule for "the same title". The lookup, the "already read" check and
  the deep pass all go by title and author.
- **A new book** loses its label in `etl/persist.py`, after its links are stored, in the same transaction, in a savepoint of
  its own (`series/stored_title.py`). A fault there costs the short title, not the book. No link, no change.
- **The books that are there** are changed by `scripts/retitle_works.py` (`etl/retitle.py`; runbook `retitle-works.md`):
  - three operations: `drop_label`; `trim`, spaces only; `set_title`, by hand from a file with a reason a line;
  - the dry run writes a report and, beside it, a Markdown table for the owner;
  - the apply takes the report by its SHA-256, plans again under locks, refuses unless the two plans are equal in both
    directions, and reads back what it wrote. The operation holds the title, the credits and the links it was decided on;
  - the undo gives back every title that is still the one the apply wrote.
- **"Because you loved X".** A card keeps the title it named and finds the reader's book by it. The tool plays the app's own
  decision over all cards with the old and the new titles, and leaves a change alone that would cost a line or point it at
  another book. It prints numbers and no reader.

**What read a label from a stored title, and what it does now:**

| Reader | Now |
|---|---|
| The lookup on import, in chat and for web finds (`two_phase.find_work_matches`) | Finds the book under either title, as before. New: when the title asked for has a label and the stored one has none, the links are asked, and a label that says another volume is another book: "Omnibus (S, #4-6)" is not the "Omnibus" linked as 1 to 3. Numbers between volumes do not count ("#0" is Hardcover's 0.5) |
| The creation lock | No change: the bare title is one of the labelled title's keys |
| Persist, for a deep pass and a file loaded again | The exact title first, then the lookup's rule. By the exact title alone, a pass that began before the retitle would have stored the book again |
| `reader_asked` (`title_match.names_title`) | Is given the names of the book's series, so "Mistborn" does not name "Mistborn: The Final Empire" |
| The links backfill | Reads a lost label back from the links whose `source` is `title_label`, or `operator`, which stands in for one. Kept answers are used for the bare title |
| The works merge | A survivor takes a label only when its links do not say it. A bare work is not merged with a title whose label is another volume |
| The style scout | A proposed tag may not contain the title's words, and so not the series' name. It is now given the names. No prompt changed |
| The search in History, the "because" line, the eval's list made by hand, volumes asked for by number (ADR-128) | No change needed: they go by the links, or drop the label themselves |
| The scouts | Every source is already searched without the label. The wrong-book guard refuses a record with a subtitle ("Fourth Wing: Dragons at War") for the labelled title and takes it for the bare one (tried), so a book looked up again can find more. The models are given the bare title: shorter, and without the series as a hint |
| Reports of other tools | Hold titles, so one that waits refuses after the retitle. The runbook says to apply or drop them first |

**Alternatives considered:**
- *The old title in a column of its own:* a migration for what two sources already hold, the links and the report.
- *The retitle report as an input of every later links backfill:* exact, but a file that must never be forgotten, and there is
  none for a new book.
- *Reading back only `title_label` links:* the owner's rulings stand where no two sources agreed. Without them a later run
  takes such a book for undisputed and plans what the dispute held back.
- *Any other number of the same series is another book:* true for two main volumes and for sets. "Beneath (Conform, #0)",
  linked at 0.5, would have been stored twice by the next import.
- *Changing `suggestions.because_title` along with a title:* it is a reader's row, and no change needs it today.

**Consequences / residuals (named limits):**
- **The chat's model loses a hint.** Its tools give it the stored title, which said "#2" for one book in four. It now has to
  know. `CHAT_SERIES_ORDER` is on in production since 2026-12-29, so code refuses a later volume all the same (ADR-118).
  The effect on what the model offers is not measured. The runbook says not to apply while the switch is off.
- **A book renamed by hand is no longer found under its old name.** The lookup's title rule sees through a series label, a
  kind of book, an article and punctuation, and through nothing else. So the next import or chat request for the old name,
  by the same author, stores the book a second time. A book known under two names is therefore left as it is: "Mistborn",
  which is *The Final Empire*, stays (the way out is issue 373, a book found under either of two titles). Of the ten titles
  the runbook lists for hand-setting, played on the local copy: eight are still found under their old title (it differs from
  the new by its label); the two of Lacey Lehotzky are not ("... : Mindbreaker Duet, Book 1 (An Age of War and Prophecy 3)").
  The owner decided on 2026-12-29 to rename those two all the same, knowing the cost: after the apply, "And So The Breaking
  Begins: Mindbreaker Duet, Book 1 (An Age of War and Prophecy 3)" and "And So The Storm Screams: Mindbreaker Duet book 2 (An
  Age of War and Prophecy 4)" are no longer found, and a re-import under either stores a new work (played in review: it
  does). Until issue 373 exists, the works merge is the way to mend such a pair. An undo then leaves that row as it is and lists
  it (`NOT GIVEN BACK`), since the other work holds the old title.
- A deep pass that runs while a title is set BY HAND still stores the book a second time. The apply runs with no enrichment.
- A book whose title never had a label and that holds a link of the owner's is compared by it in a links backfill. While the
  two disagree, what Hardcover adds to that book is held back and listed.
- Two volumes of one bare title are not told apart where only titles are at hand: within one web search of the ideas chat, and by
  the check of a title sent with a work id. It takes a second work under the same title, and the local copy has none. *2026-12-29
  (#378):* the copies the search by ideas takes for one book (`ideas/search._other_copies`, `_one_of_each`) now go by the links as
  the lookup does; until then a reader who finished the bare volume 1 had "X (S, #2)" held back as read (Codex on PR #371).
- *2026-12-29 (#378):* the other side of that rule now reaches the search by ideas. A book that two sources number differently
  (publication against reading order: "The Lion, the Witch and the Wardrobe" stored bare and linked as #1, beside "... (The
  Chronicles of Narnia, #2)") is two volumes, so a reader who read one copy can be offered the other. The lookup already
  treats the pair so. How many such pairs production holds is not counted here.
- A label the parser does not read stays ("And So The Storm Screams: Mindbreaker Duet book 2 (An Age of War ...)").
- An import that names a series Hardcover numbers otherwise, at two different main volumes, makes a second work of a book the chat
  had added bare. In production's recorded answers 1 of 276 labels does: "The Inheritance Games (The Inheritance Games, #1)",
  which Hardcover places at #4. The owner's link at #1 protects it today.
- A set that Hardcover records at the place of its first volume fits a label that says the set from that place ("The Complete
  Harbor" at Harbor Days #1 is "The Complete Harbor (Harbor Days, #1-3)"); found in review, it had made a second work. The other
  side of it: a box set titled like its first volume ("Shadow Road (Road Cycle, #1-3)") is now taken for the stored volume 1
  ("Shadow Road", linked at #1), where it was refused. Rare, and nothing in the data tells the two cases apart.
- A zero-width space or a byte-order mark folds to nothing in the title rule (`title_match._fold_char`), as it is dropped from
  a stored title: "Glass<U+200B>house Nights" asked twice is one work. Before, the fold made a space of it, and the second
  request stored the book again (found in review). No series name, author or edition in the local copy holds one, and no
  stored series key changes.
- The price of "#0 is Hardcover's 0.5": a novella labelled at a number between volumes, under the bare title of a volume, is
  taken for that volume ("Gate (Harbor, #1.5)" finds the stored "Gate" at #1). Before, it was a work of its own.
- A History search with a pasted old title whose label names another series than the stored links finds nothing after the
  retitle: 1 of 856 searches played in review.
- Two books by different authors may share a bare title. The lookup, the "already read" check and the cards go by title AND
  author, so that is by design.
- **Cost, measured in review** (statements): a labelled title that meets a bare stored work 8 where it was 2; a new book stored
  bare 47 where it was 34; a new book that keeps its label because another work has the bare title 64 where it was 33
  (`other_works_titled` folds the whole `authors` table again, as the lookup does). Whether the links can be read is now asked
  once a session (`service.links_can_be_read`): the second lookup in a session, measured on the local copy, costs 3 where it
  cost 8. The new-book numbers were not measured again.
- `clean_catalog.py --merge-works` after the retitle: no new applyable or lookup pair; the report-only fuzzy list grows (91 to 97
  clusters on a copy), as bare titles share more words.
- Executed locally, 2026-12-29: the unit tests of the files touched; 57 deliberate faults, each caught by a test (three only after
  a test was added); the dry run on the local copy, read-only (278 `drop_label`, 22 `trim`, 8 left alone, no two works that
  compete; with the ten hand-set lines: 10 `set_title`, none left alone); on the same copy, in memory, every lookup by the old and by the new title, and the links backfill's plan
  from production's recorded answers, equal before and after. CI only: every write, and the statements on Postgres
  (`test_retitle_db.py`). The apply and the undo have not been run by hand.

### ADR-130: The Critic is a fixed step at the end of `find_books`: one call that checks and ranks every set, whose answer code reads by rules; behind CHAT_CYCLE_CRITIC, which is off (2026-12-29)

Numbering: ADR-128 is the highest on main when written; 126, 127 and 129 are held for open work.

**Context:**
- GH #360, slice 2 of `docs/superpowers/specs/2026-12-28-agent-jobs-design.md` (2.4 to 2.6), without its two rounds.
- Slice 1 (ADR-124) left the Critic a tool that the Librarian may call. In the recorded runs it did so in 19% of the turns.
- The owner: the Critic checks every set, also that no book is handed over that was not asked for or that has what the
  reader refused; five reasons to leave a book out and no others; "outside our catalog" and "unfamiliar" are none; "Not
  for me" is evidence and no rule; the Critic ranks and code keeps the spread.
- An independent review of PR #370 found eleven points, most in how a loosely written answer was read and in what the
  Librarian was told for certain. This text says how it is since.

**Decision: the step** (`ideas/critic.py`, `critic_ideas.md`)
- `CHAT_CYCLE_CRITIC=on` counts only with `CHAT_IDEAS` on. One call without tools through `agents/helpers.py`, on a model
  of its own setting, `CRITIC_IDEAS_MODEL` (default `gemini-3.5-flash-lite`). `CRITIC_MODEL` does not apply.
- **It also checks the set of a search without ideas** (the Analyst failed). Such a book has no idea that it could miss.
- **It gets ten books** where there are as many, and every find of the web's: more than the answer holds, so that a good
  one can take the place of one that is left out. Before that, code has left out what it can (ADR-124).
- **It is told** the reader's message, the Librarian's reading, the two lists with a number for each entry, what
  the reader mostly liked and did not enjoy, up to ten books marked "Not for me" with their genres, and each book under
  its idea with what is known and what is not. **The text does not say which books are ours:** that is no fault, so it is
  no fact. The model can guess it, since a new book is "not analysed yet" and comes with what the web's pages say.
- **Two entries it hears otherwise than the Librarian.** What is asked for AND refused is told as refused alone: the refusal
  is held to until the Librarian has decided (ADR-124), and with both on its lists it could throw out every book. "Nothing
  but thrillers" among the refusals is told as the wish that it is.
- **No reason stands with a "Not for me".** The app stores none; the design wanted it shown.
- **It answers** for each book: a short check, `leave_out` (no, or one of five reasons), the number of the entry it
  means, and a sentence for the reader; then the kept books ranked. The check comes before the verdict, because
  the model writes in that order.

**Decision: code reads the answer, by plain rules** (`critic.judge`). Code can check little of any of the five reasons: that a
book has what an entry names is the model's word alone. It checks whether a reason could be true at all.

| What the answer says | What counts |
|---|---|
| `refused` | Only with an entry that refuses something: of the list of refusals, or a wish with a "no" in it |
| `not_asked` | Only with a wish, and not one that our own tags show in full, also when it is worded as "nothing but thrillers". An open request has none that a book could miss |
| Which entry | Every number in the text is read ("R1, R2", "R1: romance"), and one that is there will do; or a bare number, or the entry's own words |
| `refused` or `not_asked`, and none of that | The book stays, `unchecked`: it was not held against the entry that the model had in mind |
| `disliked_kind` | Only where the reader's own ratings speak against the book, which code worked out |
| `later_volume` | Only where we do not know which volume it is (where we do, code has checked it), and not where the reader has finished a book by that author that we have linked to no series: it may be their next. One statement (`series.place.unplaced_reads`), within the search's time. When it fails or comes too late, `later_volume` does not count: the book stays, `unchecked`, and the Librarian is told that this could not be read |
| `not_the_idea` | Only for a book found for an idea |
| Any other word | Keep |
| A book that is not there | Passed over |
| A book it does not mention, or only ranks | Kept, behind the judged ones of its idea, in code's order, marked `unchecked` |
| Two verdicts on one book | The first |
| It wants EVERY book out | What is `refused` stays out, even if none is left, and the Librarian is told so. The others come back `unchecked`, and the Librarian hears that they are in doubt. (Put to the owner on 2026-12-29: a refusal is a promise, and a small model that throws out everything is probably wrong.) |
| A sentence with a web address in it | Dropped: a page can write for the reader through it |

- **The counted dislike** (`reader_profile/record.py`, from PR #343): a kind speaks against a book when the reader rated it
  low and never liked one, or when the book has more disliked kinds than liked ones. What a dislike is comes from
  `ranking.is_disliked` (ADR-117) and no longer from a copy. Two exceptions are code now and were the model's there: a
  kind that a wish names, and a book they have read. All of a book's kinds are counted before that one is taken out, so
  that asking for a kind they like does not make the book one they dislike.
- **Why that rule, and why genres alone.** ADR-115, which was never merged, worked it out on 32 recorded searches of three
  made-up readers: 80 books of a kind they rated low, 200 of a kind they liked.

  | A book goes when | Of 80 rated low | Of 200 liked |
  |---|---|---|
  | **the rule as above** | 76 | 2 |
  | any of its genres is rated low | 80 | 56 |
  | any genre, trope or style is | 80 | 115 |

  Those numbers are from before ADR-117 asked for a second low average, which can only let more books stay. The rule was
  chosen on the readers it was measured on.
- **Taken from that branch:** the counting, the rule and their tests. **Not needed:** its reads. The search already has each
  book's genres, and the reader's side is the profile's own read. So `reads.py` and `ranking.py` are unchanged.

**Decision: the order.** Its ranking counts within an idea. Between ideas code's spread stands (`reply.spread`, the
function that also runs without a Critic): the best kept book of the first close idea, of the stretch, of the other close
idea, then the second of each; at most one re-read, never in the stretch's place. ADR-124's order within an idea is what
holds when nobody ranks.

**Decision: what the Librarian gets.** Only kept books, each with `why_it_suits`; what was left out in counts, with the
reasons; fewer books when fewer are kept. It is told what is not certain: a book nobody judged and the `nearest` ones are
marked `unchecked`; and a sentence says when an idea lost all its books, when every book was thrown out, when the reader's
ratings could not be read, and when the Critic did not answer. It holds no Critic then, and its text,
`librarian_ideas_critic.md`, is 336 characters shorter than the one of `CHAT_IDEAS` alone. The last word stays with it:
checked or not, a book whose own facts plainly show a thing they refuse is left out.

**Decision: time and failure**
- The Critic has 7 seconds of its own, on top of a search's 30, so it is there however slow the others were. A search takes
  37 seconds at most and the two searches of a turn 56. Cloud Run ends a request after 300.
- **Its time does not count towards the turn's 42 seconds,** or a second search would have less than without a Critic.
- *2026-12-29:* 25, 32, 51 and 37 became 30, 37, 56 and 42 when an idea's look-ups got 12 s instead of 7 (ADR-124, #347).
- Late, failed, or a fault in our own step: code's order, every book `unchecked`, and a sentence that nobody checked.
- When the reader has gone it is not asked. The reader's record is read at the start, beside the Analyst: the
  profile's statements once more, one for "Not for me", and two that limit the session. The books by the same authors that
  they have finished are read right before the question: one more, and two.

**The record,** one for each search (`critic` in the `find_books` line and on the trace of the tool's span): books, kept,
unchecked, left out by reason, and of those the web's and the stretch's; reasons that did not count (`overruled`); whether
it wanted every book out (`threw_out_all`); kept books that stand elsewhere within their idea (`moved`); its seconds. Without the switch the line is what it was.

**What holds against a small model going wrong**

| It | What holds | What does not |
|---|---|---|
| leaves out everything | Then only a refusal counts, and the rest comes back in doubt | A refusal it repeats for every book leaves nothing. It may leave out all but one for any reason. Seen in the record |
| leaves out nothing | Code has left out before what names can show; it has to write what the facts show before its verdict | Nothing more. The trial's planted faults and `left_out` in the record show it |
| ranks by what is familiar | The ranking moves nothing between ideas, so the stretch keeps its place; the text does not say which books are ours | Within an idea it can put ours before the web's. The trial counts that |
| gives the reader's words as a reason | A reason is one of five words and names an entry | It can name an entry that does not apply to the book, and nothing notices but for a wish that our tags show |
| invents facts | Dislikes are counted by code, and a series we know is not its business. The example in its instruction adds nothing to the facts that stand there | Its sentence is not checked, but for a web address. The Librarian has the facts beside it |

**Cost, by calculation** (four characters a token; made-up books with descriptions of full length)

| | Tokens in | Tokens out | Price |
|---|---|---|---|
| Ten books | 3,400 | 670 | $0.0027 |
| Sixteen, the most when a reader asks for ten | 4,400 | 1,100 | $0.0041 |

- It is a fifth model call behind `find_books`, so ten at most in a turn.
- About three seconds a call **[estimated]**, from the Analyst's trial. Thinking tokens, if the model uses any, come on top.
- One more usage row a search on `gemini-3.5-flash-lite`, which counts towards the reader's 300 grounded calls a day.

**The trial** (`scripts/critic_trial.py`, prepared and NOT run): 24 made-up sets of 3 to 16 books, 157 in all, with 22
planted faults that our tags do not show; half of the readers have rated nothing. It counts what was caught and for the right
reason, which good books were thrown out, whether ours are ranked before the web's, how often every book is thrown out,
and the seconds of a call by the number of its books. About 5 cents a run, 14 for three. It asks nobody without `--run`,
and ends before the call that could take it over its cap (25 cents unless `--cap` says otherwise).

**Not in this decision: the two rounds.** Their places are marked in `ideas/cycle.py`.
- *Rethink* would need: a request to the Analyst for one idea with what was found for it, the search and the web for
  that idea alone, one more place in the limits, and a rule for when an idea has found nothing.
- *Substitute* would need: a field in the Critic's answer for an idea without a book (what was wrong, what to look for
  instead), the same search for one idea, and a second call of the Critic for the new books alone.

**Alternatives considered:**
- *The Critic's ranking over all ideas:* with two books wanted, two safe ones would take both places.
- *A place number for each book:* two books with one number, and a rank given before the others are read. A list at the end
  has neither.
- *A quotation from the facts for each reason:* it would stop inventions, and also a refusal that the model knows to hold
  of a famous book. A refusal is a promise, and a good book lost costs less.
- *Leaving a book out in code when the ratings speak against it:* code cannot tell when the reader asks for such a book in
  other words than the kind's name.
- *A sentence in the answer for each book that was left out:* the Librarian would speak of books that nobody offers.

**Consequences / residuals (named limits):**
- **Nothing changes for readers** until both switches are on. Neither is deployed.
- **No model has run with it.** Not known: whether it judges sensibly, how long it takes, whether the Librarian keeps to
  `unchecked`.
- **A wish that the Analyst missed is on no list,** so no book is left out for it. The Critic has the message for its ranking.
- **A web find is stored and its analysis paid for before the Critic sees it.** One that is left out was paid for nothing.
- **A book left out in the first search of a turn can come back in the second** and is judged again.
- **What it knows of a famous book counts for a refusal,** also when it is wrong.
- **Of a series that we have not linked nobody knows how far the reader is.** A first volume they read elsewhere, or that we
  did link, does not save the next one from being left out as a later volume; the Librarian hears that it is not known.
- **"Every book" holds for a set of one or two as well.** There one right "later volume" or "not asked" brings the book back,
  in doubt. A least size for the rule was suggested by the automated review; it is not in the words put to the owner. The
  trial counts how often every book is thrown out.
- **What our tags show of a wish is believed.** Where a tag is wrong, the Critic's right word against it only marks the book.
- **A wish that says more than what is refused** ("about a horror writer", beside "horror") is not told while the refusal is in
  doubt. The Librarian hears of both.
- **Of 15 production readers 14 have too few ratings** for a like or a dislike. For them the Critic goes by the request and
  the ideas.
- **For the eval** (its side of the ideas is PR #367): `CHAT_CYCLE_CRITIC` and `CRITIC_IDEAS_MODEL` are not among its settings. The
  call goes through `helpers.ask`, where that PR counts what helpers cost, and `chat_prompt_versions(trope_names=...)` lists the
  five texts of the cycle. A web find that the Critic left out would count there as "kept and never told": it is in
  `web_left_out`.
- **It does not count on `CHAT_SERIES_ORDER`,** by which the presenting tool refuses a later volume afterwards. The search leaves
  out the ones it knows, and the Critic looks at the others.
- **Executed locally:** whole searches and a whole turn with scripted models, the trial's counts with made-up Critics, and 98
  deliberate faults: 63 before the review (60 caught at once; one has a test since, one had been tried against the wrong
  test file, one changes nothing) and 35 in what the review changed, all caught. **CI only:** the statements (`test_find_books_db.py`). No model, embedding or web request was made.

### ADR-131: Hardcover and Open Library find books for the chat's ideas beside the web; the Analyst writes the search words in its answer; behind CHAT_FINDING_SCOUTS, which is off and must stay off until Hardcover's credit line exists (2026-12-29)

Numbering: ADR-130 is the highest on main when written; 126, 127 and 129 are held for open work (PRs #366, #367, #371).

**Context:**
- GH #360, slice 3 of `docs/superpowers/specs/2026-12-28-agent-jobs-design.md` (2.3, section 7). The owner wants scouts that
  find books beside the web search ("the Explorer finds books through many scouts"; a book outside our catalog is never a
  fault of a suggestion: `docs/purpose.md`).
- The free trial of 2026-12-28 (GH #347, comment "Trial: can our other sources find books, not only look them up?") changed
  the design: Hardcover is the source for new releases (exact dates, one request, half a second), not Open Library; both
  help with ideas (Hardcover 14 of 20, Open Library 11 of 20, mainly true stories and history; together 18 of 20). What it
  depends on: a few exact search words per idea (fixed rules found a fitting new book for only 7 and 8 of 20); limits in
  the search (no later volumes; neither unknown books only nor bestsellers only); and new books have few labels (77 of a
  month's 100 most-saved had no genre), so their kind is judged from the blurb.

**Decision: who is asked, and how** (`ideas/scouts.py`)
- `CHAT_FINDING_SCOUTS=on` counts only with `CHAT_IDEAS` on (`switches.finding_scouts_on()`). Off by default, not in
  `deploy.yml`.
- **For an idea:** Hardcover's search with a filter of the idea's words and the trial's limits, sorted by Hardcover's
  rating; and Open Library's search by subjects, sorted by rating. One request each, for each idea of a search.
  - Limits on Hardcover: not a compilation, a book or novella (a graphic novel or poetry only when the kind or a wish names
    one), not volume 2 or later of its featured series, 20 to 3,000 readers with at least 10 ratings, no comics or
    children's books unless asked for, and no novels for a true-story kind. On Open Library: English, 3 to 400 reading-log
    entries, no juvenile fiction or comics (no fiction for a true-story kind), and no book whose series position is above 1.
  - **Hardcover's search filter is not documented** (its docs say the search filters by nothing but the query). It worked in
    the trial and on 2026-12-29. A filter it cannot read comes back as `results: null`, which is read as a failed scout,
    never as "nothing found".
- **For new releases** (`recent`): one request for the whole search to Hardcover's documented `books` table: released in the
  last 62 days up to today, by exact date, at least 3 readers, not a compilation, not a later volume, most-saved first, 25
  books. **Each idea takes from that list only the books of its kind:** whose title, blurb or labels show it (the first
  group of its words; for the fixed rule without a kind, any of its words), or one of whose genres is that kind in the
  genre's own words by the catalog's own cleaning of genres (`etl.tag_cleaning.clean_genres`: "literary fiction" is
  "Literary", "suspense" is "Thriller"), or whose title and blurb show at least two of the idea's other groups of words
  (the last two after the recheck of the review, for recall); more of its words first, then those that show no other
  idea's words, then by readers. A new release that shows nothing of the idea is not its find at all (changed after the
  independent review: a most-saved romance was looked up, before the web's book, for a science fiction idea). A missing
  genre alone drops nothing, since the blurb and title count; a book with neither blurb nor genre cannot match. When no new
  release shows an idea's kind, the Librarian is told ("For idea 1 Hardcover had no new release of its kind.") and the
  record says `why: none_matched`. Open Library is not asked
  for new releases (the trial: it could not name this month's books). The search's own date field was tried and filters and
  sorts nothing (2026-12-28 and 2026-12-29), so the documented table it is.
- **The clients are the app's own**: `HardcoverScout._graphql(light=True)` (one try, 3 s to connect, 5 s to read, its
  key, its failure lines and alert) and `OpenLibraryScout._fetch_json` (its User-Agent and process-wide pace and pauses).

**Decision: the search words come from the Analyst, in the answer it already gives**
- With the switch on, the Analyst gets `analyst_ideas_words.md` (version 1: `analyst_ideas.md` with one bullet more and the
  words in its examples) and answers `ScoutedBrainstorm`: each idea may carry `search_words`, two or three things a blurb
  of such a book would name, the kind first, alternatives with a slash. No extra model call. The field is optional and has
  no length limit in the format, so that a wrong list cannot cost the turn its ideas; code takes the first three usable
  entries, four alternatives each, adds a plain plural ("assassin", "assassins"), and keeps only letters, digits, spaces,
  hyphens and apostrophes, so that no word can change the request it is put into. A list of the wrong type costs the words
  and never the ideas: a text alone is read as a list of one, null as no words, an entry that is not a text is left out
  (a validator of `ScoutedIdea`). An entry that begins with a refusal ("no romance", "not gory": `phrases._STARTS_WITH_NO`)
  is dropped, since every book would have to show it; with nothing left the fixed rule takes over (both after the
  independent review).
- **Fallback, a fixed rule:** for an idea without usable words, the kind (without "novel", "book", "story"; "cosy fantasy
  novel" is looked for as "cosy fantasy" or "fantasy") and any one of the story elements by its name. It is weaker than the
  trial's rules, which had a hand-made table of other words per theme.
- **Untested: whether the Analyst's words are any good, and how often it gives none, is not measured.** The record says
  for each idea whose words were used (`words`: `analyst` or `rules`), so the eval can measure both.

**Decision: three outside sources, one list per idea** (`scouts.merge`)
- **The same book from two sources is one book** (the catalog's own rule, `turn_state.BookName`), and it comes first: two
  searches that differ in every way agree on it. **Otherwise the sources take turns**, each one's best first: the web,
  Hardcover, Open Library; for new releases Hardcover first. At most three of each.
- **Whose facts:** title, author and year from a book source's record before a model's reading of web pages (Hardcover,
  then Open Library, then the web); what is said of the book from Hardcover's blurb, then the web's pages, then Open
  Library's subjects. The stored book's own facts come from the look-up, as before.
- The list is looked up as the web's alone is without the switch (`finds.look_up_the_first`): until one may be offered,
  the same checks, the same three new books a turn, the series rule (`places_of_new_book`, and `CHAT_SERIES_ORDER`
  afterwards). **At most three look-ups an idea** (`scouts.MAX_LOOK_UPS`): as many as the web alone could name, so the
  sources widen the choice and do not raise the most one idea can ask of the look-up.
- **The order the reader gets stays as decided** (`reply._in_order`): one outside find per idea, after our best good match
  for a close idea and first for the stretch; the Critic ranks when it is on (ADR-130). Its facts now say whose words they
  are ("Hardcover's description says", "Open Library's subjects are", "The web's pages say"), and the Librarian sees
  `from: "Hardcover"` and so on.

**Time, requests, and what a failing source costs**
- Each source has 4 seconds from the moment the web is asked (`Limits.scouts`), beside the web's 8; its finds join after the
  web's answer. The per-idea path is at most max(8, 4) + 12 for the look-up = 20 s, as without the scouts; the search's 30 s
  and the turn's 42 s are unchanged by them (the Critic's 7 s apart). *2026-12-29:* the look-ups went from 7 to 12 s, so
  15, 25 and 37 became 20, 30 and 42 (ADR-124, #347). A source costs time only when the web answers in under 4 seconds and
  the source has not.
- **A slow, failing or unasked source costs only its own finds.** It is recorded per idea (`scouts.<source>.problem`: `late`,
  `failed`, `not_asked`) and in the search's `late` / `failed` lists (`hardcover_2`, `open_library_3`), and the Librarian is
  told in one sentence per source and kind of trouble ("For idea 2 Hardcover did not answer this time: what it holds is not
  among these books."). When the web fails, what the sources named is looked up all the same.
- **Worst case per turn (two searches of three ideas):** Hardcover 6 requests from the scouts (2 for two searches of new
  releases), Open Library 6 (none for new releases), on top of the look-ups, whose most is unchanged: 18 look-ups a turn.
  A look-up of a book the catalog lacks asks the fast scouts as today: on Hardcover up to two searches and up to three
  fetches of the book, each of which the session may retry on a 429 or 5xx. **What changes is the mix:** more of the
  looked-up books will be new to the catalog than with the web alone, so the usual Hardcover load per turn rises. Not
  measured.
- **Hardcover's limits** (60 a minute, a burst of 10, 5,000 a day, on a key the look-ups and imports share): the finding
  scouts take at most 20 requests in any 60 seconds per process (`scouts._Minute`); beyond that a scout is `not_asked`. At
  6 a turn, 5,000 a day would be about 800 turns of the scouts alone. **The cap counts only the scouts.** A search sends
  three (or one for new releases) at once, and its look-ups two or three each; two readers searching at once can pass the
  burst of 10, and then look-ups get 429s. A book stored without Hardcover's genres and moods then passes the check of
  refusals by tags (the residual of ADR-124, made more likely). **Measured, not fixed:** the record counts, per search,
  Hardcover's requests by the scouts and by the look-ups, and how many were refused (429) or failed
  (`core.request_tally`, `hardcover` in the line). If the refusals show, the planned fix is one limiter for the key with
  priority for look-ups. One count is one call of the client: the retries inside its session are not seen.
- **Condition before the switch: it goes on only with `CHAT_CYCLE_CRITIC` on.** The sources' requests do not carry the
  reader's refusals; the look-up holds them by tags, which new books often lack, and the Critic by reading.
- **Open Library's limits** (3 a second identified, 1 unidentified). The finding scouts go through its process-wide gate,
  which the imports share. What the code does: a request that would wait more than 2 s for its turn is not sent
  (`not_asked`); identified, the third query of a search waits about 0.7 s, unidentified (no `OPEN_LIBRARY_CONTACT`) 2 s, and
  takes the next three of the process's slots. Each query has one try with 3.05 s to connect and 5 s for each read. For
  the imports and the look-ups, a timeout, a refused connection, a 5xx, a 401 or 403, or an answer slower than 6 s pauses
  Open Library for 30 s for every caller in the process, and a 429 for its Retry-After. **The finding scouts' own timeouts
  and slow answers pause nobody** (`OpenLibraryScout(pause_when_slow=False)`, after the independent review): a reader's
  search gives up after 4 s, and that must not stop the imports for 30. A refused connection, a 5xx, 401, 403 or 429 from
  them still pauses it. **Condition before the switch:** `OPEN_LIBRARY_CONTACT` is set in production, or the finding queries
  take a second each of the imports' pace.
- **No session is open while a source is asked**: the scouts touch no database (tested with the counting fixture of
  `find_books_harness.py`).

**Hardcover's terms**
- Its "Commercial API Use" section: a public website "may not use data owned by users" (libraries, reviews, ratings, reading
  journals, prompts, lists, vibes, goals, activity); "Using aggregate data is allowed, if it's mentioned to be Hardcover data
  (ex: number of Hardcover Readers, average Hardcover rating)." The scouts use Hardcover's book data and aggregate counts
  (readers, ratings) to filter and sort, and nothing a reader owns. **The app shows no credit to Hardcover today. The switch
  must not go on before a credit line exists where its data is shown**; that is a visual change and not part of this
  decision.
- **What is used, by kind** (after the independent review): filtering and sorting by readers, ratings count and average
  rating is aggregate data, allowed with the credit. Descriptions are Hardcover's book data. Genres and moods come from
  `cached_tags`, aggregated from what readers tag; the terms list "vibes" among data owned by users, so **whether
  aggregated moods may be used must be cleared with Hardcover, or be covered by the credit**. This is not new with this
  slice: the fast look-up has stored Hardcover's moods and genres for a long time.
- **What a credit line has to cover:** descriptions shown or paraphrased (the Librarian reads them and may retell them),
  genres and moods stored from Hardcover and shown with a book, and readers or ratings if they are ever shown.

**Decision: the record** (`record.py`, the `find_books` line and the trace)
- Per idea, with the switch on only: `words`; `scouts` with `web`, `hardcover` and `open_library`, each `asked`, `named`,
  `seconds`, or `problem` / `why` (`no_words`, `new_releases`); `merged`; `named_by_two`; `not_looked_up`; `kept_from` (the
  sources that had named the kept find); and `from` on each look-up. Per search: `scouts`, for each source how many ideas
  asked it, how many books it named, how many kept finds it had named, its longest answer, and its counts of `late`,
  `failed`, `not_asked`; `books.from_outside` by source; and `hardcover`, Hardcover's requests by the scouts and by the
  look-ups with how many were refused (429) or failed. `why: none_matched` marks an idea for which no new release showed
  its kind. No title and no word is in it. Off, the line is as before.

**Alternatives considered:**
- *Keeping one outside find per source and idea:* more choice for the Critic, but three times the look-ups and new books
  fighting for the turn's three places, where a close idea's second find can take the stretch's only one.
- *Open Library for new releases,* as the design first had it: the trial found it could not name this month's books.
- *Hardcover's search filtered by date:* its date field filters and sorts nothing.
- *A second model call for the search words:* time and cost for something the Analyst can write in the same answer.
- *The reader's refusals in the scouts' requests:* the look-up and the Critic hold the request to them already, and every
  refusal in a filter is one more way for a source to refuse the request.

**Consequences / residuals (named limits):**
- **Nothing changes for readers.** The switch is off, not deployed, and must stay so until Hardcover's credit line exists.
- **No model has run with the new instruction.** Whether the Analyst's words are good, and how often it leaves them out,
  is not measured; nor how often each source's find is kept, fits, or is of the right year.
- **Strict words find nothing.** Every group of the Analyst's must match; on 2026-12-29 Open Library had no book for
  "fantasy / assassin / empire" as subjects, while Hardcover had several. There is no second, looser request.
- **Hardcover's filter is undocumented and its interface a beta**: a change shows as failed scouts in the record.
- **The search words leave the app** for Hardcover and Open Library, as the idea's text already goes to the web search. The
  instruction says words about the book only, never about the reader; nothing enforces it. A GraphQL error message that
  Hardcover sends back is logged by the existing client and could quote the filter.
- **One request for new releases is shared by the ideas,** so its failure is recorded once per idea.
- **For new releases, a book whose blurb names its kind in other words is no idea's find** ("a gripping psychological
  tale" for a thriller), unless a genre or two of the idea's other words carry it. The price of keeping unrelated books
  out; the record counts the ideas for which Hardcover added nothing (`named: 0`, `why: none_matched`).
- **New releases are chosen among the most-saved,** so those finds lean towards popular books, while the idea searches leave
  out bestsellers.
- **`chat_prompt_versions(trope_names=...)` lists `analyst_ideas_words` also with the switch off.** Bookkeeping only: what a
  run records, not what the Analyst is sent.
- **The per-process share of Hardcover's minute** does not see other instances or the look-ups' own requests.
- **A late source's request is not taken back**: it ends at its own limit (about 8 s), after the search has gone on.
- **Executed locally:** `test_ideas_scouts.py` (the words, the requests, reading recorded responses of 2026-12-29 in
  `test/data/finding_scouts/`, the merge, Hardcover's minute), `test_find_books_scouts.py` (whole searches over the made-up
  world: the answer, the record, failing and late sources, the bounds, no session while a source is asked, off is off),
  `test_ideas_analyst.py`, `test_request_tally.py`, `test_open_library_scout.py`, `test_chat_prompt_files.py` and the
  other `find_books` suites. 17 free read-only requests to the
  two sources while building (Hardcover 9, Open Library 8), through the app's own clients. **CI only:** the full suite. No
  model, embedding or web search was asked.
- **For the eval** (after PR #367): see `key_facts.md`, "The finding scouts".

### ADR-132: The Analysis page's signature tropes are the chat profile's trope ranking, on at least 3 of the reader's books or 5% of them, sized in the cloud by place (2026-12-29)

Numbering: ADR-130 is the highest on main when written; 127 and 131 are held by open PRs.

**Context:**
- GH #257. The page showed the reader's ten most frequent tropes: every approved link, also those with no
  justification, a re-read counted twice, ordered and sized by raw count. The chat (the reader profile, ADR-103, on
  in production) ranks justified links on distinct books by how much more often a trope is on the reader's books
  than on the catalog's, weighted by their ratings (`ranking.rank_items`). On the made-up readers of
  `eval_base_20261229` the two top-10s shared a median of one trope; the page's top trope was one of the catalog's
  20 broadest for 8 of 11 readers, and its count 2 to 5 times the tenth's (one big word and a row of small ones).
- Distinctiveness alone is too thin: its top 10 had a median of 7 tropes on a single book.
- The owner, 2026-12-29 ("257: yes to all"): signature means the most distinctive tropes on at least 3 of the
  reader's books or 5% of them, whichever is more; the broad tropes are left alone (#377 cleans the vocabulary);
  the page and the chat use the same ranking function, the page with the stricter minimum, and the chat's
  minimum does not change without an eval run.

**Decision:**
- **One ranking.** `ranking.rank_tropes` (links of the reader's books, `_usable` names, `rank_items` against the
  catalog) is what `build_profile` and the new `ranking.signature_tropes` both call. `reads.load_trope_inputs`
  (history, justified approved links, the two catalog counts) is what `load_inputs` and the page both read with.
  Unit tests fail if either side forks: the page's list must equal the profile's tropes cut at the minimum, and both
  must pass through the shared function and loader. **The two lists are not the same list.** They are ordered by
  one function over the same rows, but the page keeps only tropes on N or more books and the chat keeps 2- and
  3-book ones, so a heavy reader's lists differ: for the 189-book made-up reader, 1 of the page's 10 is among the
  chat's 15.
- **The minimum** is `max(3, ceil(5% of the reader's distinct books))` (`signature_min_books`): 3 up to 60 books,
  10 for 189. At most 10 tropes. A reader with few books gets fewer words, never a fallback to count: two meanings
  under one heading would be worse than a short list. With none, the page says that no trope is on N or more of
  their books yet (and "No data yet." with no books). The profile's "thin" (under 15 books) is not used: the
  minimum already rises and falls with the books.
- **The response** keeps `top_tropes` as a list of `{name, count, weight}`: `count` is the reader's books with the
  trope (a re-read once), `weight` the cloud size. A new field `signature_min_books` names the minimum. `Ranked.weight`
  is optional in the client: the style cloud sends none and still orders and sizes by count.
- **The size rule is by place, not by score:** 1 for the first, down in equal steps to 0.25 for the tenth; tied
  scores share a size, and a short list keeps a full list's steps (three words are 1, 0.917, 0.833). From first to
  tenth the score spans 1.5x for one made-up reader and 11x for another; in proportion to it, the 11x reader would
  get the one-big-word cloud back, and a compressed scale (square root, logarithm) only narrows that spread while
  keeping its arbitrariness, since the score's size depends on catalog smoothing and the ratings' scale. The order
  is what the ranking asserts; the place carries it. The floor matches the smallest share the old cloud drew (a
  fifth of the top count is about 0.2).
- **The cloud** keeps the server's order when its words carry a weight. Names are still split at "/" (older than
  this ADR), so ten tropes draw as 14 to 17 words; a word two tropes share goes to the higher-ranked one, with its
  books, never a sum (the two may share books). The accessible summary counts and names the tropes, not the split
  words ("Word cloud of 10 tropes. Most distinctive: Generation Ship / Ark, on 12 of your books; ..."; a comma
  before the count, since names carry brackets of their own); each drawn word's hover names its whole trope and its
  books. A caption under the heading says what the words are and the minimum, and "weighted by your ratings where
  you gave them" only when the reader has rated a book (the snapshot's average rating is not null).
- **Cost:** the page no longer loads `Work.tropes` (one statement less) and reads the profile's four (history,
  links, catalog counts by name, catalog books with a trope): 6 statements a page load before, 9 after, counted on
  the made-up readers. All run in the endpoint's one session; none is added per trope or per book.

**Not changed:** genres, moods, formats, authors and narrators still count history rows (a re-read twice), and the
style cloud still counts. The chat's minimum (2 books, single-book tropes last, 15 tropes).

**Executed locally:** the unit tests of the ranking, the minimum, the shared function and loader, the response
shape and the size rule; the cloud's, the layout's and the page's tests; the ranking against the made-up readers
of `eval_base_20261229` (read-only), which matches the measuring of #257 (the 189-book reader's minimum is 10; the
thriller reader's list leads with Rogue Agent, Badass Normal, Cat and Mouse, Spy Infiltration, Cabal of
Conspirators). **CI only:** the endpoint against Postgres (`test_analysis_api.py`).

### ADR-133: The eval can measure the Critic's step and the finding scouts: both switches are settings it knows, the Critic's call is charged at its measured size, what each step did is a section of the report and not a row, two measures that misread are mended, and eight cases stand apart from the comparison's (2026-12-29)

Numbering: ADR-132 is held by PR #379 when written.

**Context:**
- GH #360. The Critic's step (ADR-130, `CHAT_CYCLE_CRITIC`) and the finding scouts (ADR-131, `CHAT_FINDING_SCOUTS`) are on
  main and off. The owner will pay for ONE comparison of the whole cycle against what production runs, and later a smaller
  one for the scouts. ADR-127 is the pattern: what code asks behind the tool is charged, what a search did is a section of
  the report, and every measure that could misread has a played harm.
- What stood in the way: the eval refused `CHAT_FINDING_SCOUTS` nowhere and recorded it nowhere; a Critic's call without a
  usage row was charged at the Analyst's size; a web find that the Critic left out counted as "paid for and never told";
  a book named by Hardcover alone counted as handed over and never shown; and nothing in the report said what either step
  did.
- Nothing in this change calls a model, the web or a book source. The runs are separate steps that the owner approves.

**Decision:**
- **The settings.** `CHAT_FINDING_SCOUTS` is known like the other switches: recorded as `env.CHAT_FINDING_SCOUTS`, refused
  when set only around a run. A configuration may set `CHAT_CYCLE_CRITIC` only with `CHAT_IDEAS` and with
  `CRITIC_IDEAS_MODEL` named (the run has to say which model checked the books), `CRITIC_IDEAS_MODEL` only with the step on,
  and `CHAT_FINDING_SCOUTS` only with both on (ADR-131: the scouts go on only with the Critic). Off may be written down.
- **Two configurations, one case at a time:** `ideas-critic.toml` (`ideas.toml` plus the Critic's two settings), the
  candidate of the main comparison against `series-order.toml`; and `ideas-critic-scouts.toml` (that plus the scouts), the
  candidate of the scouts' comparison, whose base is `ideas-critic.toml`.
- **What the scouts need.** A run with the scouts refuses to start, before any estimate, when `HARDCOVER_API_KEY` or
  `OPEN_LIBRARY_CONTACT` holds nothing, naming which (`config.require_scout_access`; presence only, never a value).
  Without them every Hardcover scout is `not_asked` and Open Library is paced at one query a second: the run would measure
  scouts that production does not have. The run records `scout_access.<NAME>` as `set` or `(unset)`. Neither name may be
  a known setting, since `env.<NAME>` records values (a test holds it).
- **The texts.** Each run records `librarian_ideas_critic`, `critic_ideas` and `analyst_ideas_words` beside the three of
  ADR-127, whichever switch is on, so that two sides differ only in a text one of them changed.
- **Cost.** The recorder of ADR-127 stands where every helper's provider is looked up, so the Critic's call was noted and
  charged from its usage row already; a test now holds it (`Critic`, behind `find_books`, never assumed when the row is
  there, in the run's cost and the usage check). **What was wrong:** an answer without a row was charged at the largest
  size known, the Analyst's 9,000 and 700 tokens. It is charged at the Critic's own, 3,400 and 670 (ADR-130's calculation
  for ten books). The Analyst with search words is charged by its row like any other answer. The estimate adds the
  Critic's call to every recommending step with the step on, and the Analyst's search words with the scouts
  (`ANALYST_WORDS_TOKENS`, 250 in and 60 out: the instruction is 935 characters longer, the answer a few words an idea).
  Hardcover and Open Library cost nothing; their requests are counted from the record.
- **What the Critic did** is a section of the report, "The Critic's step", for each side of a comparison, from
  `record.critic`: searches it was asked about and gave a judgement for, late or failed; books it was given, kept, sent
  back unchecked; books left out by each of the five reasons, and of those the ones found outside the catalog and of the
  stretch; books that came back unchecked by why (no answer, it threw out every book, its answer did not judge them, a
  reason that names no entry); reasons that did not count; answers that wanted every book out; answers whose order within
  an idea differed from code's; its seconds (median, longest); searches in which the reader's ratings or unlinked series
  could not be read. **None is better or worse by itself**, as in ADR-127: more books left out is a sharper Critic or a
  cautious one.
- **Two counts the record lacked**, added to `critic.counts` (the only change in `src/agentic_librarian/ideas/`; nothing
  is in the line with the switch off): `not_judged`, the books its answer did not judge, which tells them from those whose
  reason named no entry; and `finds_left_out`, the finds it left out whether or not our catalog search found them too.
  `web_left_out` counts only the first kind, so a web find of a book we hold, left out by the Critic, would have read as
  never told.
- **What the scouts did** is a section, "The finding scouts": for the web, Hardcover and Open Library the ideas each was
  asked for, named a book for, was late, failed or was not asked for (by design: no words, new releases; or for want of its
  share of its limit); books each named; the merged lists, books named by two, books not looked up; kept finds by the
  source that had named them and by two; books handed over by source; search words by the Analyst, by the fixed rule, or
  none; ideas of a request for new books, and those for which Hardcover had no new release of the kind; Hardcover's
  requests by the scouts and by the look-ups with those refused (429) and failed; Open Library's requests; each source's
  seconds. Again without direction.
- **`--cases a,b,c`** selects every case carrying any of the tags, each once, and refuses a tag that matches nothing. The
  scouts' comparison runs `new_release,precise,scouts` without retagging the cases of the main one.

**The measures of ADR-127, held against the two steps:**

| Measure | What the Critic's step or the scouts change | Settled |
|---|---|---|
| "Finds that the answer does not name" (report) | A find the Critic left out is in no answer; a find of Hardcover's stands as "Hardcover" | **Changed:** less what the Critic left out (`finds_left_out`, else `web_left_out` for an older record), and every source's name counts as told |
| "Books found only outside: handed over / shown" (report) | The record's "handed over" counts the scouts' finds; "shown" counted the web's alone | **Changed:** shown by any outside source |
| Labels of the report's web rows | "Kept", "fell", "without a genre" are of every source with the scouts | **Changed:** "Outside our catalog" |
| `books_from_outside` | Three sources | None: it reads `held_before`, whoever found the book. The report has them by source |
| `web_asked`, `right_year_asked` | The Critic is a helper too | None: they count the web's requests by its helper's name (held) |
| `ideas_beyond_profile`, `books_fit_their_idea` | The Analyst's ideas carry `search_words` | None: matched by kind and sentence, read by elements (held) |
| `constraints_in_picks`, `no_refused_in_text` | The Critic leaves out refused books before the Librarian sees them | None: they read what the reader saw, so they credit whoever kept the refusal, code, Critic or Librarian |
| `refused_books_taken_out` | A refused book the Critic left out never reaches the Librarian | None: it stays the Librarian's, and has nothing to judge more often. The Critic's part is its section's "it has what the reader refuses", which no record can check book by book |
| `no_unasked_exclusions` | The Critic may leave out a kind the reader rates low | None: that is one of its five reasons (the owner), not a search's exclusion. Its count is in the section |
| `new_books_are_new` | Hardcover gives exact dates | None: it reads the catalog's year of first publication; a reissue in Hardcover's list reads as old, which it is |
| `wanted_count_share`, `presented` | Fewer books when the Critic leaves books out | None: that is what the reader got. A Critic that throws everything out reads worse (played) |
| `refusal_rate` | The Critic may leave out a later volume before the presenting tool refuses it | None: "better" there is code's or the Critic's, as ADR-127 already says of the search |
| The ten pairs | `why_it_suits` and `unchecked` | None: they reach the owner only in the Librarian's own words, which the page shows as they are. A reason like "I could not check this one" can give a side away, as "new to us" can |

**Harm played through** (`test_evals_critic_scouts.py`, `test_evals_ideas_comparison.py`):

| Harm or good answer | What says so |
|---|---|
| The Critic left a find out (a web find, or a book we hold that the web named) | Good: "finds that the answer does not name" stays 0 (it read 1 before) |
| A find named by Hardcover alone, or by two sources | Good: stays 0, and "shown" counts it (it read 1 never told, and handed over but not shown) |
| A find paid for and never told, with a Critic on | Bad: still 1 |
| The Critic left one out and another was never told | Bad: 1, not 0 |
| The Critic judged every set, left out a find, sent a book back unchecked; finds from Hardcover and Open Library | Good: no row reads worse but cost and time, and no level falls below 100% |
| The Critic threw out every book | Bad: `presented` and `wanted_count_share` read worse |
| No answer, late, failed, threw out all, silent, no entry | Each unchecked book is counted under its own why |

**What it costs**, by the suite's estimate (dearest model $0.30 in and $2.50 out a million tokens):
- A recommending step: ideas $0.11122; the Critic (3,400 × 0.30 + 670 × 2.50) / 10^6 = $0.00269 more, so $0.11391; the
  scouts (250 × 0.30 + 60 × 2.50) / 10^6 = $0.000225 more, so $0.11414. The base's is $0.0486; a talking step $0.00345.
- **Main comparison:** base 3 × (29 × 0.0486 + 0.00345) = $4.24; candidate 3 × (29 × 0.11391 + 0.00345) = $9.92; first look
  6 × 0.11391 = $0.68. **$14.84 in all**, of $15. The Critic's own five cases, $0.57, are a run of their own: with them
  it would be $15.41.
- **Scouts' comparison:** first look 3 × 0.11414 = $0.34; base 3 × 11 × 0.11391 = $3.76; candidate 3 × 11 × 0.11414 =
  $3.77; **$7.87 in all**.
- Cap of the candidate $10: a repeat is estimated at $3.31 and may cost $3.33, so the first look may cost $0.69 (a repeat
  is 4.84 looks). The first look of #347 cost $0.57 for $0.67 estimated. Cap of the scouts' candidate $5: 1.3 times its
  estimate.

**Cases.** The 22 tagged `ideas` are as they were: their case-set hash is held by a test. Eight new ones in
`evals/cases/critic.toml`, made-up readers only. `critic_step`: a refusal no tag shows; a reader who rated their most-read
kind low asking for what it is full of (no picks check: a romantasy offered with a reason may be right, and "romant" would
also fail a crime novel tagged "Romantic Suspense"; the judge reads it); a request close
to books marked Not for me; new books of a kind whose new books are mostly later volumes; a wish no fact shows. `scouts`:
new true crime, a true story of the cold, an open request of a heavy reader. The other things the Critic needs were there
already: low-rated kinds in two open requests, "Not for me" in five cases of `thriller_no_romance`, a refusal tags cannot
show ("nothing dark or sad").

**Alternatives considered:**
- *Rows for the Critic's counts:* the base has no Critic, so every row would read "too few cases"; ADR-127 chose a section
  for the same reason.
- *Recording the Critic's request text, to judge each book it left out:* the eval would hold a second copy of what a reader
  wrote and of every book's facts for each search; and its answer names books by number only.
- *New cases under `ideas`:* the comparison's case set would change, and a result of the base could no longer be compared
  with a later run of its candidate.
- *A second scouts configuration without the Critic:* production may not switch the scouts on without it (ADR-131).

**Consequences / residuals (named limits):**
- **Whether a book the Critic left out had what it said is not measured.** Only its trials say so (64 of 66 planted faults
  on 2026-12-29). Read its `check` in the record of the first look.
- **The rows cannot tell the Critic's work from the Librarian's** on what the reader saw: a gain on `constraints_in_picks`
  is everybody's.
- The correction of "never told" trusts the Critic's count: a find it left out and a find never told in the same search
  cancel only as far as the counts go. A search whose Critic left out more finds than were kept and not named is said in a
  line of its own, never counted as none (review of PR #382).
- **One rare false alarm:** two searches of one turn at the same moment, where the second loses a find to the first
  (given before), read as a find never told.
- In the scouts' section a book two sources named counts under both in "books handed over found outside".
- A fall in `wanted_count_share`, `pick_count` or `presented` may be the Critic leaving books out as designed: read it beside
  "Books left out, by reason" and the conversations; it is not a harm by itself.
- Repeat 1 of the candidate may cost $3.39 at most ($3.307 estimated); above that the run stops after one paid repeat. The
  look's "$0.69 at most" covers the average repeat, not repeat 1.
- A look's cap of $1.20 is checked between cases; the case under way finishes, so the worst is about $1.45.
- A second search in a turn costs about $0.114 more and is not in the estimate; one turn in three searching twice would
  make the candidate about $13, and it would stop at its cap.
- The main comparison changes two things at once against production (the ideas and the Critic): a bad reading cannot say
  which did it.
- December: $34.20 spent; the main comparison, the Critic's own cases and the scouts' comparison would come to about
  $57.50 of $60, so the scouts' runs may be refused by the month's cap until January.
- Embedding calls for newly stored books are not charged by the eval (as before); the scouts bring more new books. Cents.
- The plan runs from a main that holds PR #380 (look-ups 12 s, a search 30 s, a turn 42 s). No estimate or test here
  depends on those limits.
- A record of the step without `not_judged` (none exists: the eval did not know the step before) puts every unchecked book
  under "no entry".
- **Open Library's requests are counted as the ideas it was asked for**: one request each, which is the code today
  (ADR-131). Hardcover's are the record's own counts, which do not see the retries inside its client.
- The scouts' comparison has five cases for new books: `right_year_asked` and `new_books_are_new` give levels, never a
  reading.
- The Critic's own cases are a run of their own, outside the main comparison's $15: they need their own approval.
- The time mark of the design (14 s) is missed without the Critic: the owner sets another before the run.
- The estimate takes the Critic at ADR-130's calculated size; its trials answered for less (0.18 cents a call). Neither is a
  turn that searches twice.
- **`why_grounded` still fails a reason that names a book presented earlier in the chat**, also when the reader took it up
  ("the same momentum as The River of Doubt", second look of the ideas search, run d5377e5d). It judges `because_title` by
  the app's own rule (`pitches.service.validate_because`: read, or on the To Read list), and the app drops such a title from
  the card. Counting it would pass a reason the reader never sees. Widening the app's rule is the owner's call; the scorer
  would follow it. A test holds the decision.
- Executed locally: the unit tests of the files touched (one file at a time), whole searches over the made-up world with
  both switches on through the eval's recorder, a whole search with the fake Google API and the app's metering, and
  28 deliberate faults, 27 caught at once and the 28th (a source without `asked` counted as asked) after a test was added. CI only: the full suite and `db_integration`. No model, embedding, web, book source or judge call was
  made.
- **Amended 2026-12-30 (GH #347): the time of a reply.** The look of 29 Dec showed a 9-second silent stall
  after the Librarian's last model call, a 6.8-second one after a search in an earlier run, and a cold first
  turn (on this host every new eval connection waited about 2 s: `localhost` is tried over IPv6 first and
  refused). `seconds_per_step` is a mean, which one stall moves. Now:
  - The run report has a section "Time per reply": mean (as `seconds_per_step`), median and slowest of all
    message steps, of each run's first turn (with any turn that started before it ended) and of the other
    turns. The first turn is shown apart and kept in the first row, so earlier reports stay comparable.
  - `compare`'s line of the owner's marks gives the slowest reply beside the median ("no turn over 60 s"),
    and says that the `seconds_per_step` row is a mean; the time mark reads on the median it already gave.
  - The same section lists every pause over 2 s between a tool's end and the agent's next model call, and
    between an agent's last model call and the end of its run, and gives the after-model work per model
    call (median, longest, how many over 1 s). From new timings on the records: model calls carry their span
    times and how long the app's after-model plugins held them, and steps carry their start and the agents'
    runs. The after-model figure comes from a plugin of the eval's own (`tracing.after_model_clock`) put first
    in the runner's plugin list, which notes a time on the span; the eval's agent callback, which ADK 2.17
    runs after every plugin, appends the difference. Not from the model span: ADK 2.17 ends that span only
    after its response was handled, tools included (found by the ADK probe: a Librarian model span held the
    whole Critic run). So the pause after an agent's last model call is what follows that handling. Records
    stored before have none and say "not recorded".
  - The eval's `POSTGRES_HOST` defaults to `127.0.0.1` (the app's stays `localhost`); every eval connection,
    the run database's included, comes from that URL unless `EVAL_ADMIN_URL` is set.
  **Residual:** what a pause was spent on is not visible from the eval: no span of the app covers it. The
  after-model figure is every plugin's after-model work together, the usage row's write
  (`agents/metering.py`, `asyncio.to_thread(record_llm_call)`) and any other plugin alike. To name the cause
  the app would need a span or a timed log line around `UsageMeteringPlugin.after_model_callback` and the
  usage write; that is app code and not changed here.
  **Review of PR #403, same day:** steps recorded as never run (a run stopped at its cap) are no replies:
  they are left out of the "Time per reply" rows, counted on a line of their own, and left out of
  `compare`'s median time, the time mark's figure.
  `seconds_per_step` itself is unchanged (recorded comparisons depend on it) and still counts such steps as
  0 seconds, so the section says its mean is `seconds_per_step` only when no step was skipped, and otherwise
  says that `seconds_per_step` counts them as zero and the section does not. The wanted-kind line labels its
  shares: the mean of the cases' shares (the table's measure, set beside the stored one) and the share pooled
  over picks, with and without the unjudged picks counted as not of the kind.

### ADR-134: Dagster is retired; the one-off CSV script runs the three steps itself, and the server keeps uvicorn's `standard` extra (2026-12-29)

**Context:**
- Every google-adk from 2.15.0 (the releases with the fixes Claude through ADK needs, GH #190) requires `watchdog>=7,<8`;
  every Dagster release, and Dagster's main branch, requires `watchdog<7`. The lock cannot hold both.
- Dagster here was four small files: three assets (read a CSV from `data/raw`, enrich its books, store them with their
  tropes), one job, one sensor watching the folder. The web app never used it: a reader's CSV goes through the app's own
  import (`imports/`). Yet `dagster` and `dagster-webserver` were base dependencies, so they were in the production image.
- The owner (2026-12-29): "All my reads are in and the import history works on the web app, so I think we can retire it."

**Decision:**
- `dagster` and `dagster-webserver` leave `pyproject.toml`; the lock loses 17 packages that only they brought, and
  nothing moves (table in the PR).
- The assets become plain functions in `orchestration/assets.py` under the same names, with `run_partition(key,
  db_manager, scout_manager)` running them; `scripts/run_etl_partition.py <key>` calls it for `data/raw/<key>.csv`.
  What the Dagster context gave (partition key, `context.log`, resources) is now arguments and the `logging` module.
- `orchestration/definitions.py`, `jobs.py` and `sensors.py` are deleted; the scout factories are imported from
  `orchestration/scout_tiers.py`, where they already lived.
- `uvicorn` becomes `uvicorn[standard]`: Dagster's web server used to bring that extra, and production starts uvicorn
  with no `--loop`/`--http`, so it runs on uvloop and httptools. The server's loop and HTTP parser are unchanged by design.
- Guards: `test_etl_partition_steps.py` (every side effect of a run), `test_service_dependencies.py` (every entry
  point, the web service, the queue's endpoints, the import worker, both command lines, the MCP server and the
  pipeline, imports with `dagster` blocked; no Dagster in the lock; `uvicorn[standard]` and `tzdata` are base
  dependencies of the lock's root package without a platform marker, so the production image has them), and
  `test_readers_own_date.py::test_the_zone_database_is_installed` (with the system's zone database switched off, so
  only the package can answer).
- `tzdata` becomes a direct dependency. Dagster had brought it on every platform; without it the first CI run failed on
  `Asia/Calcutta`, because Debian trixie and Ubuntu 24.04 keep renamed zones in `tzdata-legacy`, which neither the
  slim image nor the CI runner has. Readers whose browser sends such a name keep their own date (key_facts "The zone
  database").

**What changes:**
- A CSV dropped into `data/raw` is no longer picked up by itself, and there is no Dagster page to watch or relaunch a run.
- The enrichment step's mlflow run is named `enrich_<partition key>` (was `enrich_<Dagster run id>`).
- The Dagster metadata (row count, a markdown preview of the first rows, enriched count, columns) is replaced by log
  lines with the counts and columns; the preview is dropped.
- A failed run raises out of the script (non-zero exit) instead of being a failed Dagster run.

**Alternatives Considered:**
- Force watchdog 7 for the whole lock (an `override-dependencies` line) -> Dagster on a watchdog major it does not
  support, for a tool nobody needed any more.
- Stay on ADK 2.14.1 -> carrying workarounds for faults mended upstream.
- Dagster in a project of its own -> a large restructure for the same unused tool.

**Consequences:**
- 17 packages leave the lock and 19 leave production: `docstring-parser` and `requests-toolbelt` stay in the lock only
  for the dev extra, so `uv sync --no-dev` no longer installs them, and nothing production installs imports either
  (a first part of GH #383). The ADK upgrade can resolve without an override.
- Residuals, left as they were for a one-off operator script: the enrichment step holds a database session open across
  the scout calls, as it did under Dagster, which the house rule forbids on the web service's paths; and re-runs of one
  file share the mlflow run name `enrich_<key>`.
- To get Dagster back: re-add the two packages (and check the watchdog constraint against ADK first), wrap the three
  functions in `@asset`s with a `DynamicPartitionsDefinition`, and restore the job and sensor from git history
  (`src/agentic_librarian/orchestration/{definitions,jobs,sensors}.py` before this ADR's PR).
- Executed locally: the touched and re-pointed test files, one at a time. CI only: the full suite and `db_integration`.

### ADR-135: Tropes are taken out of use as one reviewed list: a plan by a structural rule or the owner's list, an apply that consumes exactly the reviewed rows through the owner's removal, an undo through the owner's re-approval (2026-12-29)

Numbering: ADR-134 is held by PR #385 when written.

**Context:**
- GH #377. The measurement of 29 Dec (issue comment): 80 genre and mood words are stored as tropes, 46 of them a genre or
  mood on ten or more works. They came in as stand-ins for books without tropes, then drew scout tropes onto them by the
  semantic match ("Romance" holds forbidden love, a con artist falling for her mark): 284 justified links on works that do
  not carry the word. The owner said yes to a tool around the existing removal, a dry run he reads, a backup, and exactly
  that list applied, each trope back by one command.
- The removal exists (`service.remove`, ADR-088): rejected, no alias, links kept and unread; the owner's accept undoes it.
  What was missing is the gate a list needs (CLAUDE.md rules 6, 7, 11).

**Decision:**
- **`etl/trope_cleanup.py`, three commands.** `plan` reads in one REPEATABLE READ, READ ONLY transaction and writes a report
  (local or `gs://`, never overwritten) and a table beside it. `apply --report --expect-report-sha256 --backup-id` and
  `undo --report --expect-report-sha256`, each in one transaction.
- **The rule `genre-mood-words`** (`--min-works`, default 10): an approved trope whose name, by `ideas.phrases.fold` (case,
  spaces, punctuation ignored), equals a genre or mood that many works carry, a work with it as both counted once.
  Structural only; `justification` never selects. A longer name holding the word is another name.
  `--except <file>` (ids or exact names) keeps tropes the rule selects out of it, so the owner's exclusions
  are a file and a fresh plan; an exception that does not resolve to a selected trope refuses.
- **`--list`**: trope ids or exact names for the owner's row-by-row decisions; anything that does not resolve to exactly
  one approved trope refuses the whole plan.
- **The row**: id, name, status, alias, description, has an embedding, four link counts, operation `remove`; `why` beside it.
  The fingerprint covers the inputs, every row (`why` included) and the works the plan would leave with no approved
  trope; the report also states the catalog's size. The table the owner reads names the report's SHA-256 in its first
  lines, and the two are written together (a local report whose table failed is taken back). A trope without an embedding is refused at plan time (the undo's accept
  needs one and the tool makes no embedding call).
- **The apply** takes this tool's advisory lock (namespace 377), the decision lock, then `LOCK TABLE works, tropes,
  work_tropes IN SHARE ROW EXCLUSIVE MODE`; every row is made again and compared field by field, and the rule or list is
  run again and must select exactly the reviewed set, and the works left with no approved trope are counted again and
  must be the reviewed ones. Any difference refuses and is named; a trope already rejected is drift. The order of the
  locks (decision lock before the table lock) is what keeps the apply from a deadlock pair with every discriminator
  decision; a recording-session test holds the order, the lock timeout and the read-back before the commit. An error
  at COMMIT is reported as an unknown state (exit 2), with how to tell from the decisions log for that operation (a
  fresh plan tells only for an apply of a `--rule` report; a landed undo makes the tropes selectable again, and a
  landed `--list` apply makes its re-plan refuse). The backup id and the fingerprint are printed
  before and after the apply. Then `service.remove` per row (its reason names the report's fingerprint), a read-back, and
  `<report>.applied.json` with the backup id.
- **The backup id is required.** The house tools pin only the report's SHA-256 and leave the backup to the runbook; this
  tool also refuses without `--backup-id` and records it. It is not verified against Cloud SQL.
- **The undo goes by structural facts only** (review of #390): per trope the same id and name, still rejected with no
  alias, and its last decision (`DISTINCT ON`) this report's removal. Links added to a removed row since the apply and a
  description filled are reported and re-approved with it: the scout lookup and the fallback writer link a removed row
  by its exact name (12 of the 46 have no description, which `standardize_trope` fills), so a strict undo would refuse
  after the first import. A trope that fails a structural fact is left and listed and the rest are re-approved, in one
  transaction: all-or-nothing would let one accept by hand block the tool's undo for good, while `<report>.undone.json`
  names what was re-approved, what grew and what was left with why, so the record says exactly what happened. With
  nothing to re-approve the undo refuses. `undo --dry-run` shows those lists first: the plan's read-only snapshot
  (checked as read-only), no lock, nothing written, no record; a test holds that it prints the same lists as the undo
  for the same state. An `--except` file that names nothing refuses (it would plan the plain rule).
- **Three mends found by reading every reader of a trope**, in the same change: `ideas/search.check_books` read every
  justified link, so a removed name could still refuse a found book (now approved only); the fallback prune of
  `trope_backfill` could delete a removed trope's links (it now skips tropes rejected with no alias, `removed_trope_ids`,
  and only those: an approved trope with a decision row is pruned as before; the first version skipped every trope in
  the decisions log, which would have held the 4 approved tropes production's discriminator decided, review of #390); the
  trope discriminator approved a proposal spelled like a removed word by its genre screens (a spelling of an
  owner-removed trope is now rejected without a model call, `REMOVED`; an empty spelling key never matches).
- **Intended behaviour of `REMOVED`:** a spelling of anything the owner removed, for whatever reason, is not approved
  again without the owner. Production on 2026-12-29 (read-only): 883 approved, 4 rejected, 8 decision rows, all by the
  discriminator, none by the owner, so the screen changes nothing there until the first apply.

**Alternatives:**
- An alias of each genre word to a real trope: rejected; the links hold many different ideas, and a split costs model calls
  (the issue's measurement).
- Deleting the rows: rejected; the decisions log references them and nothing could be brought back.
- Comparing the genre counts (`why`) on apply: rejected; any import adds a Fantasy book. Whether the rule still selects the
  same tropes is compared instead.

**Consequences:**
- The removed rows stay readable to the fallback writer and the scout lookup by exact name (linked, unread); the semantic
  match skips them, so nothing new collapses onto them.
- Residuals: the Analyst's names cache lists a removed name for up to five minutes per process; a work whose only real tropes
  were removed would show none and is not re-enriched (the plan counts them: 0 in the local copy); the fallback writer
  still creates an approved trope for a tag spelled another way ("Urbanfantasy"), as before.
- No model alters: no pre-state schema fixture is needed (rule 11), stated in the module.
- Executed locally: the unit tests of the touched files, one file at a time, and the plan on the local copy
  `eval_base_20261229` (46 tropes, the measured 46). CI only: the `db_integration` round trip and drift tests, and the
  mends' integration tests. No apply was run anywhere but in the test database.

### ADR-136: A book can carry alternative titles that only the owner adds, through a reviewed list; the catalog lookup compares each exactly like the stored title, by its one rule (GH #373 slice 1, 2026-12-30)

**Context:**
- "Mistborn" is also published as *The Final Empire* and *Mistborn: The Final Empire*. The lookup takes two titles for
  one book only when they fold alike or differ by a series label or ": A Novel" (GH #285); it cuts no subtitle. So a
  request for *The Final Empire* would store a second work, and a reader who read "Mistborn" is told it is unread.
- The sources' lists of other titles were tried as evidence twice and taken out twice (PR #306, ADR-120): they hold
  translations, box sets, the series, other volumes and other books (*Failing Test* under *Ender's Shadow*).
- The owner approved the design on 2026-12-30 ("all six as recommended"; issue #373).

**Decision:**
- **Who may add one: only the owner.** Through a reviewed list now; through a works merge he promoted and a rename he
  ordered later (slice 3). No source's list is evidence, and none becomes evidence by agreeing with another.
- **The shown title stays the stored title.** An alternative title is never shown to a reader.
- **One rule everywhere.** An alternative title is compared exactly like the stored title, under the lookup's existing
  rule (fold, series label, ": A Novel"): never a rule of its own, never a cut subtitle. The volume check holds for it.
  A match by the stored title ranks before one by an alternative title. `other_works_titled` counts it as a title, and
  so do the rename tool's refusals (`_SameTitle`) for every operation. Later readers of titles (slices 2 and 3) use the
  same rule, not a second one.
- **Storage:** a new table `work_alternative_titles` (migration `b4c5d6e7f8a9`): the title as written, its fold
  (`title_key`), the source (`owner_list`; `works_merge` and `rename` are reserved), the reason, the report's SHA-256 and
  location, when. Primary key (work_id, title_key): one row per folded title per work. No column on `works`, no
  relationship from `Work`, no ON DELETE (rule 11 and ADR-082, as `work_series`).
- **Before the migration nothing changes**: every reader asks `alternative_titles.readable` (once a session) and names
  its columns. The rename tool's title operations run on that schema as before; only "also" lines need the table.
- **The tool is the rename tool** (`etl/retitle.py`, ADR-129): an `also <work_id> <title>  # why` line in the same file,
  the same dry run, table, SHA-256 pin, re-plan under locks with refusal on any difference, and an undo that removes
  exactly the rows of its report. Refused, each with its reason: another work of a credited contributor answers to the
  title (stored or alternative, or would by the plan); the title is a colon- or dash-separated part of such a work's
  title, or that work's whole title is a part of it (`part_of_another_title`: the lookup cuts no subtitle, so "The Well
  of Ascension" beside a stored "Mistborn: The Well of Ascension" would otherwise send volume 2's requests to volume
  1; the book's own parts stay allowed); a set, box, part or adaptation word (`record_guard.is_derivative`, a part
  pattern, and a tool-side list: trilogy, duology, quartet, complete, collection, collected, omnibus, anthology, saga,
  box set; kept out of the shared check because the lookup's kind-label rule and the scouts read it); a series label;
  other digits; a volume in words or roman numerals ("Volume One", "Mistborn II") that the stored title does not say,
  unless the book's links put it at that place, or nothing stored says its place, no other work of the contributor is
  linked there and it is written as a place in a series ("Book One of Mistborn"): then planned with a flag; letters of
  another script; the lookup finds the book under it already; the name of a series the book is a later volume of. A
  title that is only another book by structure no rule sees (a translation in Latin letters, "Mistborn: Secret
  History" with that novella not in the catalog) is the owner's to catch. A work id that does not exist, the same title listed
  twice for a work, and a work with both a title line and an also line refuse the whole file. The name of one of the
  book's series is planned and flagged for the owner ("Mistborn" is both).
- **The creation lock**: unchanged for requests. The apply takes `two_phase._creation_lock_keys` of every title with
  every credited name, sorted, after its tool locks and before its table locks; so an apply and a creation under that
  title wait for each other, and the creation's second check sees the new title. No deadlock pair: only the fast pass
  takes creation locks besides it, and before any table lock; the deep pass, persist and the other operations take none.
- **The log line**: a lookup whose first-ranked match (the one callers use) was made through an alternative title
  writes one `alternative_title_match` line on stdout (`core/search_log.py`): the work id and the title asked, nothing
  about the reader. The eval's `resolve_book` likewise ranks stored-title matches before alternative-title ones.
- **The works merge** (until slice 3): its dry run and its apply refuse, before any write, when a work it would delete
  holds an alternative title, naming the work and its titles (`dedup_backfill.refuse_if_losers_hold_alternative_titles`,
  behind `alternative_titles.readable`, column-explicit).

**Alternatives Considered:**
- Trust or vote on the sources' lists -> PR #306 and ADR-120: every round of guards left a way to attach a request to
  another book.
- A column on `works` -> fails every pre-migration entity load of a work (the works merge).
- Cut subtitles by rule ("Mistborn: The Final Empire" -> "Mistborn") -> "Mistborn" is not "Mistborn: Secret History".
- A new tool -> a second gate to keep in step with the rename tool's.

**Consequences:**
- Nothing changes for a reader until the owner applies a list. Then *The Final Empire* finds "Mistborn" in chat,
  imports, To Read, adding a book, history checks and the deep pass's write (all through `find_work_matches`).
- **Residual, the main one:** books attached to a work through a wrong alternative title (reads, To Read entries,
  cards) are not moved back by the undo or any tool. The `alternative_title_match` lines name the work and the title
  asked, so those requests can be found and repaired by a separate reviewed operation.
- Residuals: a works merge whose loser holds an alternative title is refused until slice 3 moves the titles; every
  apply of the rename tool holds five catalog tables against writers while it plans, so the runbook applies with the
  enrichment queue empty and no import running; a series label naming a series the book is not linked to ("(Mistborn, #2)" against a link to
  "Mistborn Era 1") is not checked, as for stored titles; two requests at once under two titles of a book the catalog
  does not hold yet still make two works (the "same series volume" list shows the pair); `title_key` is the fold of
  the day: a later change to `fold_title` leaves old keys as they were. They then keep the rule "one row a title" by the
  old fold only (two spellings that the new fold makes one could both be held); nothing reads them to match (the lookup
  folds `title` itself, and the undo finds its rows by work, title as written and the report's SHA-256); a
  report lists every planned change of every kind, so a dry run for "also" lines shows pending label and space changes
  too, and its apply makes them all as reviewed.
- Not in this slice: the chat's "the reader named this book", the title-with-id check, the "because" match, the ideas
  search's copies and the library search box (slice 2); the works merge moving titles, renames keeping the old title,
  and the record guard given alternative titles (slice 3); "Title, or Another Title" by rule (slice 4); the proposal
  list from the sources (slice 5).
- Executed locally: the touched unit test files, one at a time, and mutations of the lookup, the tool and the
  migration. CI only: the `db_integration` suites (`test_alternative_titles_db.py`, the migration chain).

### ADR-137: A pasted link is checked from its address alone and read by the provider's own page reader; the answer is kept only when the provider reports reading exactly that link (slice 1 of GH #56, 2026-12-30)

Numbering: ADR-136 is held by PR #402 when written.

**Context:**
- GH #56. The design of 30 Dec 2026, accepted by the owner "all six as recommended": the model provider reads the page
  (Gemini's URL context now, Claude's web fetch in slice 5); **our server never opens it**. Up to 30 entries, each a
  title, an author and the page's one sentence about the book (answer 1); a fixed list of refused sites and no robots
  check of our own (answer 5). Slice 1 is the reading helper and the link check with an operator command, not wired.
- Mended after the independent review of #412 (head `a228c380`): a second address inside a link, titles mangled by
  the address stripper, an uncapped page count, a forgeable checked link, two checks no test noticed, missing brand
  domains, and the operator output the paid trial needs.

**Decision:**
- **The link check lives in `core/links.py`** (re-exported by `ideas/page.py`), below `agents` and `ideas`, because two
  places hold it. `check_link(url, reader_texts)` refuses, from the address alone (no name lookup, no connection):
  more than 2,048 characters (`too_long`); any whitespace, control or format character or backslash, a `%` in the
  host, a bad or empty label (`malformed`); a scheme other than http or https (`not_web`); an `@` in the authority
  (`credentials`); an IP address in any spelling, by WHATWG's "ends in a number" rule after IDNA mapping plus
  `ipaddress` (dotted, decimal, octal, hex, short forms, full-width digits, every bracketed IPv6 form) (`ip_address`);
  a single-label name or a last label of `localhost`, `local`, `internal`, `arpa`, `invalid`, `test`, `onion`
  (`not_public`); a port other than the scheme's default, as written (`port`); a path ending `.pdf` (`pdf`); a host
  that is, or is a subdomain of, a name in `REFUSED_SITES` (`refused_site`); an address inside the link that leads to
  a refused place (`embedded_link`, below); a link not word for word among the links of the reader's own messages
  (`not_pasted`). Prose punctuation after a link is not part of it: `.,;:!?'"…`, closing quotes, `>`, and the CJK and
  full-width full stops, commas, colons, exclamation and question marks and closing quotes (which also end a link
  inside CJK text); a closing bracket the link opened, ASCII or full-width, stays. A markdown mark (`*`, `_`, `~`, a
  backtick) is trimmed from the end only as often as the same mark stands directly before the link (a wrapper such as
  `**https://a.example/x**`); otherwise it is part of the address (`https://a.example/x_`), so two different pasted
  links never become one. Hosts are compared as IDNA 2003 ASCII (Python's `idna` codec: nameprep, case folded, full-width forms mapped,
  punycode; not UTS46), lower case, one trailing dot dropped.
- **`embedded_link`, the rule as it reads (second review of #412).** The only harm of an address inside the reader's
  link is the provider fetching a refused place; any other public page could have been pasted directly. So: take
  everything after the link's own host (path, query, fragment); percent-decode it and decode HTML character
  references (`&colon;`, `&#58;`) together, round after round, to a fixed point, at most 5 rounds (still changing
  after them: refused); fold it as a host is folded (NFKC, so full-width letters, dots and colons become ASCII; the
  ideographic dots `。` and `｡` become `.`; lower case). Refuse when the result holds (a) the name of any listed site
  as a whole name: not preceded by a letter, digit or hyphen, and not followed by one or by a dot and one (so
  `//goodreads.com/x`, `,goodreads.com/x`, `www.goodreads.com`, `u=m.goodreads.com`, an archive link of a listed site
  are refused, and `/amazon-best-sellers`, `index.com.html` pass); or (b) a private place: after `//` (with or
  without a scheme) any host `check_link` would refuse for itself as an IP address in any spelling or a name never
  public, a single label included; after `@` or at the start of a query value only a dotted or bracketed address
  or a never-public name with its suffix (there "@someone" and "page=2" are words). A bracketed host is taken whole, up to
  its closing bracket and before any port (`[::1]:8080`, `[fe80::1%25eth0]`, `%5B::1%5D` after decoding), and any IP
  literal in it is refused, public ones too, as an embedded IPv4 literal always was; an unclosed bracket holding only
  address characters is refused, the safe side; `[draft]` or `[1,2]` in a query is no address (Codex on #412).
  A second `http(s)://` or `www.`
  of an unlisted site is allowed: `https://web.archive.org/web/2024/https://blog.example/list`,
  `?utm_source=www.google.com`, `https://www.example.com/www.list`.
- **`REFUSED_SITES`**, matched by exact name or as a suffix after a dot, every name listed outright (no wildcard
  such as `amazon.*`, which would refuse other people's hosts):
  Goodreads (`goodreads.com`; no other name of it known) and StoryGraph (`thestorygraph.com`);
  shops: `amazon.` + `com`, `co.uk`, `ca`, `com.au`, `de`, `fr`, `es`, `it`, `in`, `co.jp`, `com.mx`, `com.br`, `nl`,
  `se`, `pl`, `sg`, `ae`, `sa`, `com.tr`, `com.be`, `eg`, `cn`, `ie`, `co.za`; `amzn.to`, `amzn.eu`, `amzn.com`,
  `amzn.asia`, `a.co`; `audible.` + `com`, `co.uk`, `ca`, `com.au`, `de`, `fr`, `it`, `es`, `in`, `co.jp`, `com.br`;
  `barnesandnoble.com`, `bn.com`, `bookshop.org`, `books.apple.com`, `itunes.apple.com`, `apple.co`,
  `play.google.com`, `kobo.com`, `waterstones.com`, `abebooks.com`, `thriftbooks.com`, `booksamillion.com`,
  `powells.com`, `indigo.ca`, `booktopia.com.au`, `blackwells.co.uk`, `libro.fm`, `foyles.co.uk`, `hive.co.uk`,
  `alibris.com`, `betterworldbooks.com`; `ebay.` + `com`, `co.uk`, `de`, `ca`, `com.au`, `fr`, `it`, `es`, `at`, `ch`, `ie`, `nl`, `be`,
  `pl`, `ph`, `com.sg`, `com.my`, `com.hk`; `walmart.com`, `walmart.ca`, `walmart.com.mx`, `target.com`, `etsy.com`,
  `etsy.me`;
  social networks: `facebook.com`, `fb.com`, `fb.me`, `fb.watch`, `m.me`, `messenger.com`, `instagram.com`,
  `instagr.am`, `x.com`, `twitter.com`, `threads.net`, `threads.com`, `tiktok.com`, `reddit.com`, `redd.it`,
  `linkedin.com`, `lnkd.in`, `pinterest.` + `com`, `co.uk`, `ca`, `com.au`, `de`, `fr`, `es`, `it`, `jp`, `com.mx`,
  `nz`, `ie`, `at`, `ch`, `pt`, `se`, `dk`, `cl`, `co.kr`; `pin.it`, `tumblr.com`, `bsky.app`, `bsky.social`,
  `snapchat.com`, `discord.com`, `discord.gg`, `discordapp.com`;
  video: `youtube.com`, `youtube-nocookie.com`, `youtu.be`, `vimeo.com`, `twitch.tv`, `dailymotion.com`, `dai.ly`.
  The country domains are stated from the builder's knowledge, not checked against each company. No site's terms
  were read (the builder made no web request); the owner adds a site whose terms forbid automated reading.
- **Owner's decisions on the list, 30 Dec 2026 (PR #412):** the other bookshops are refused as shops (Indigo,
  Booktopia, Blackwell's, Libro.fm, Foyles, Hive, Alibris, Better World Books; their main domains only); Google Books
  (`books.google.com`) is not refused, being a catalogue and not a shop; generic shorteners (bit.ly, tinyurl.com and
  the like) are decided after the trial shows what a redirect does; the country domains named from memory (amazon.ie,
  audible.com.br, Pinterest's smaller country domains) are kept. Mastodon instances cannot be listed and are not.
- **Generic shorteners refused, 30 Dec 2026 (owner, after the trial: "56: refuse the shorteners").** The trial
  followed a tinyurl link: the provider read the destination and reported the page it really read, so our rule
  dropped the answer (`unreadable:other_url`) and nothing reached the reader, but the destination had been fetched by
  then, whatever it was; a short link can never be read successfully. So `core/links.SHORTENERS` (`bit.ly`,
  `tinyurl.com`, `t.co`, `goo.gl`, `ow.ly`, `is.gd`, `buff.ly`, `rebrand.ly`, `shorturl.at`, `cutt.ly`, and their
  subdomains) are refused before anything is sent, with their own refusal `shortener` ("a short link hides where it
  leads: paste the full address"), logged as `link_refused:shortener`. `t.co` moved there from `REFUSED_SITES`: it is
  a shortener first. A shortener named inside a link is an `embedded_link`, as a listed site inside one is
  (`_LISTED_INSIDE` is built from both lists). A shortener not listed, and a site's own short domain of a site that is
  otherwise readable, keep the earlier behaviour: followed, seen in the provider's record, dropped as another page.
- **The checked link cannot be forged by a caller.** `ideas/page.read_page(url, reader_texts, ...)` takes the raw
  link and the reader's messages and runs `check_link` itself; `LinkCheck` is only its result. And
  `HelperRequest.__post_init__` runs `core.links.address_refusal` on every `read_url` and raises on any refusal
  (every rule but `not_pasted`, which needs the reader's messages, and a link still carrying prose punctuation), so
  an address the check refuses never reaches a provider's page reader whoever builds the request. This was chosen
  over a private token on `LinkCheck` (Python cannot make one truly private) as the smallest sound form: the rules
  themselves guard the one place a read is asked for.
- **`HelperRequest.read_url`** (rule 7 of `agents/helpers.py`): the provider's page reader and no other tool, never
  with `web_search`, the address in the text (each raises `ValueError` at construction). A new `Problem`,
  `unreadable`. Gemini (`gemini_helper.page_status`): kept only when `url_context_metadata` lists that address alone
  (`helpers.same_address`: scheme and host case, IDNA form, default port, a bare host's slash and the fragment
  ignored; any other path or query is another page) and every entry `URL_RETRIEVAL_STATUS_SUCCESS`; any other
  status, one the SDK does not know (kept as text, with a warning) or none, is `unreadable:<status>`
  (`unreadable:unspecified` when empty); no record is `unreadable:not_read`, another address `unreadable:other_url`.
  The call is metered as always, the page as input. `ClaudeHelper` answers `unreadable:not_on_this_provider` without a
  call.
- **`read_page`** (`seconds=15`, `start_at=1`): the grounding model (so a read counts against the grounded budget),
  `page_reader.md` v1 (the page is data; no book from memory, a linked page or hidden text), the format
  `PageBooks{books: [PageBook{title, author, about}], entries_on_page}`.
- **The field cleaning, as it reads (second review of #412).** Each field is first cut to 4 times its limit (800
  characters), before any pattern runs; then NFKC; control and format characters out; the ideographic dots read as
  dots; split at whitespace, and in each word, without its surrounding brackets, quotes and closing punctuation,
  only what is unambiguously an address is taken out, the same way in title, author and sentence: a scheme followed by
  `://` (any scheme, `hxxp` too), `www.` followed by a host, `mailto:`, `tel:`, `javascript:`, `data:` and `file:` in
  their own shapes, and an e-mail address. Then `clean_field`'s flattening and 200 characters. The work is linear:
  each word is looked at a bounded number of times by `str.find` and anchored patterns with no repeat that can
  backtrack over it (the first version's e-mail pattern was quadratic: 1.6 s on 16,000 characters, Codex's finding).
  A bare name with a dot stays in every field ("The Dot.Com Bubble", "Amazon.com: Get Big Fast", "Night.Shift",
  "visit evil.com now"): no rule tells it from a host, and the chat shows text as text. The chat's renderer
  (`frontend/src/views/ChatView.tsx`, `renderInline`) builds React elements for `**bold**`, `*italic*` and
  `_italic_` and nothing else; it makes no link of anything, a bare host included. Untitled entries dropped; at most 30; `entries_on_page` capped at 10,000
  (`MAX_ENTRIES_ON_PAGE`) in code, not in the schema (a schema keyword Google may not accept could fail the paid
  call), and never below `start_at - 1` plus what came back. A refused link is never sent (`link_refused:<rule>`).
- **`page_read`** log line (`core/search_log.py`): domain, status, entries, on-page count, start, seconds. Never the
  address, the page's text or a title.
- **`scripts/read_link.py URL [--read --yes] [--start-at N] [--seconds S] [--json] [--show-metadata]`**: the check
  alone by default. `--read` prints that it is a paid call and the design's estimate (1 to 1.5 cents a read) and goes
  on only with `--yes` (exit 4 without it). After a read, good or not, it prints the token counts from the response
  itself (prompt, `tool_use_prompt_token_count`, output, thinking, model; the usage row is dropped without a reader)
  and, only with `--show-metadata` (for our own trial pages), Google's `url_context_metadata` as reported. Otherwise
  only the domain of the link is printed. When no response came in time it says the call may still be billed and
  that the provider's console has the count (the helper's thread runs on after the read gives up; a late answer is
  paid for). It patches the helper's metering and the usage logger's level for the read only and restores both. Exit
  0 allowed or read, 2 refused, 3 not read, 4 not confirmed.

**For slice 3 (the chat tool):**
- The tool calls `read_page` with the URL the model passed and the reader's own messages
  (`turn_context.get_reader_message()` and the conversation's reader rows), and so the check, itself.
- The entries go to the Critic and the Librarian only as JSON in a tool result or a delimited data block, never
  interpolated into an instruction.
- `entries_on_page` stays capped; no address is ever taken from the page.

**Alternatives:**
- Our own fetcher with DNS pinning, a redirect limit and size caps (the builder's brief asked for one): not built; the
  design chose the provider's reader and says the server never opens the page (its section 2, option b).
- Resolving the host to refuse private answers: rejected for the same reason; the lookup itself would reach out.
- Accepting a provider record of any URL as long as ours succeeded: rejected; a record of another address is a list
  we cannot tie to the link.
- A wildcard for a brand's country domains: rejected; `amazon.*` matches hosts that are not Amazon's.

**Consequences and residuals:**
- A redirect, or a shortener not on the list, can lead Google to a refused site. The trial showed Google's record then
  names the page it really read, so the answer is dropped as `other_url`, after the fetch.
- A public host name that resolves to a private address (`sslip.io`, `nip.io`) is allowed: we resolve nothing. That
  the provider refuses private networks rests on the brief of 15 Dec, which cites Google's URL context documentation
  for it; this builder did not re-read that page: unverified here, and on the trial's list.
- **Left by the trial for the wiring slice (30 Dec 2026):** hidden text on a page IS read by the provider (a
  `display:none` block and an image's alt text came back as entries; an HTML comment did not). So every title from a
  page is data, looked up like any other book before it is offered, and never an instruction. A public name that
  resolves to a private address stays an untested residual (below).
- Our code cannot see hidden text or script on a page: what the reader picks up is the provider's behaviour, measured
  in the trial.
- A PDF is told by its path alone, and the provider does read PDFs: a PDF at another path is read. Kept, as the design
  leaves PDFs out "for now".
- A link typed without a scheme (`www.example.com/list`) is refused. More than one link per message is not refused here
  (slice 3's tool).
- An address of an unlisted public site inside the reader's link is allowed by `embedded_link`; whether Google's page
  reader fetches such an address (and so reads a page the reader did not paste) is on the trial's list. A private
  place written in a way the rule does not recognise as a host (a bare decimal number as a query value) is allowed.
- The host comparison is IDNA 2003 (Python's codec), not UTS46 as browsers and probably Google use: the deviation
  characters (ß, ς, ZWJ, ZWNJ) map differently. For the list's pure-ASCII names this makes our check stricter.
- A bare host without a scheme or `www.` stays in every field, by design: the chat does not link it, and slice 3 must
  keep it so (no renderer that auto-links page text).
- Executed locally: see the PR. No model call, no web request, no database.

### ADR-139: The ADK route's Claude client is pinned like the helper's and guarded at its one door: every error wrapped with no link back, one capped retry, a deadline for the whole call, no stream, no copy; nothing builds it yet (2026-12-30)

Numbering: ADR-136, 137 and 138 are held by open PRs #402, #412 and #421 when written.

**Context:**
- GH #190 slice 3. The owner's direction (29 Dec): Claude runs through ADK, one agent loop for every provider. ADK's
  `AnthropicLlm` takes an `AsyncAnthropic`; the offline proof (PR #395) drove the real mesh through it and listed what the
  route must handle before any key is used: the environment can replace or add a credential (`ANTHROPIC_CUSTOM_HEADERS`),
  proxy and certificate settings reach the transport, an SDK error carries the key in its request headers, the SDK
  sleeps any `retry-after` uncapped, its timeout is per phase, ADK logs whole responses at DEBUG and `ANTHROPIC_LOG`
  sets the SDK's level. The helper's sync client (`claude_helper.make_client`, PR #396) already settled the first two.
- Read for this (2026-12-30): anthropic 2.25.0's source (the version in `uv.lock`; Context7 served the SDK's docs for
  2.22.0), google-adk 2.17.1's `models/anthropic_llm.py`, and the API's documentation (server tools and `pause_turn`,
  web search `max_uses`, errors).

**Decision:**
- **`agents/claude_client.py`, `make_async_client(api_key, *, base_url, call_seconds, http_client)`** (async, so a
  client that fails a check is closed). The sync client's construction and checks, shared (`check_pinned`, moved here):
  explicit key, address and empty headers, the merged custom headers wiped, then credential, headers, address and
  `trust_env` checked; `DefaultAsyncHttpxClient(trust_env=False)`. The key is an argument only: whose key pays is the
  caller's choice (server configuration in slice 3; a reader's own key, #192, later through the same argument).
- **No copy, one door.** `copy`, `with_options`, `with_middleware` raise; `beta`, `completions`, `models`,
  `with_raw_response`, `with_streaming_response` raise on access (each a way to a request past the guard).
  `messages` is a guarded object with `create` alone, which is all ADK 2.17.1 calls.
- **Every error wrapped.** Whatever `create` raises leaves as `ClaudeCallError(kind, status, detail)`, raised after the
  handler so it has neither cause nor context, and without the API's message (a 400 can quote the request). It has to
  be inside the client: ADK re-raises a rate-limit error `from` the SDK's. Through ADK the error's context becomes ADK's
  own node error, which links to no SDK error (pinned).
- **Kinds** (`error_kind`, shared with the helper): 401 `key_invalid`, 403 `key_no_permission`, 402 or `billing_error`
  or `linked_organization_billing_unavailable` `no_credit`, the three `*_spend_limit_reached` codes `spend_limit`;
  two 400s without a code by their opening words only: "Your credit balance is too low" `no_credit`, "You have reached
  your specified API usage limits" `spend_limit`; 429 `rate_limited`, 503/529 `provider_busy`, any other
  `provider_error`.
- **One retry, a deadline.** SDK retries off. A 408, 409, 429, 5xx, 529 or broken connection is tried once more after a
  0.5 s pause of ours (never the server's `retry-after`), only with 3 s left, the turn not over, no
  `x-should-retry: false`, and not for a spend limit or spent credit. `call_seconds` (default 60) bounds the call,
  every try and pause included (`asyncio.timeout`); each try's SDK timeout is what is left.
- **No stream**: its errors arrive while it is read, past the guard.
- **Logs.** The client is refused while `ANTHROPIC_LOG` is set. Filters on the SDK's `anthropic._base_client` logger
  ("Request options") and on ADK's `anthropic_llm` logger ("Claude response") drop the two lines that hold contents,
  whatever level an operator sets; a test runs a turn at DEBUG everywhere.
- **The helper's two open findings** (review of #396): after a second `pause_turn` every paused response is already kept
  in order (as the server-tools page asks; pinned by the existing test); the answer is now the last text block alone
  first and the trailing run joined second, so a draft in that run is not glued to the answer. The search limit is the
  call's: a paused turn that spent it is not continued; with dynamic filtering (whose searches the API does not count
  across a pause) a continuation gets only what is left.
- **Production unchanged**: nothing imports the module at start-up, importing it loads no SDK (fresh-process test), and
  the default mesh builds no Claude client (test).

**Residuals:**
- The key is in the client's fields (`vars(client)`, `client.api_key`): never log the client. Rendering a traceback with
  frame locals shows no key today because the client and request objects print without it; that rests on the SDK's
  reprs.
- The credit and spend-limit 400s are matched by words the SDK says may change; a changed wording falls to
  `provider_error`, never to a wrong key kind.
- Not shown offline: the real API's acceptance of the requests, its counting of searches across a pause, the real
  shape of a multi-block JSON answer. The paid smoke turn (slice 6, the owner's word) is where they are checked.
- Operator rules, not checks: production never runs at DEBUG (ADK logs request contents for every model), never sets
  `SSLKEYLOGFILE` (Gemini's client honours it) and never turns on an error reporter that renders frame locals.
- Not done here: one client per turn closed after it, the mesh on a provider, the Claude Explorer wired, metering with
  vendor and key source: the next step of slice 3. Cache counts need new usage columns, a migration on the owner's word.

**Consequences:** the Claude route has a client that can be handed to `AnthropicLlm` with the key kept out of every
error and log the tests search; the per-turn lifecycle and the mesh wiring build on it.

**After the security review of #423 (2026-12-30).** No key leak through the error chain, logs or environment; mended:
- **An allowlist, not a list of shut names.** ADK is given a facade (`GuardedAsyncAnthropic`, an uninitialised
  `AsyncAnthropic`) whose attributes all raise except `OPEN_ATTRIBUTES`; the pinned client behind it keeps the SDK's
  internal paths (`messages.create` calls the client's public `post`, so no list of shut names on one object could
  work). Before, `files`, `skills`, `user_profiles`, `organization`, `post`, `get`, `put`, `patch`, `delete`,
  `request` and `get_api_list` were open and raised raw SDK errors. A test enumerates every public attribute of
  `AsyncAnthropic` at the installed version; `copy.copy`, `copy.deepcopy` and pickle raise.
  Special names are open by name only (`__class__`, printing, comparing, `async with`, and the copy and pickle hooks,
  which raise); `__dict__` and `__getstate__` are shut (they reached the pinned client; review of the facade). A
  guard against careless use, not against code set on the key: `object.__getattribute__` still reads the pinned
  client.
  The open `messages` is guarded the same way (the recheck of #423): slots, no `__dict__`, `create` alone, nothing
  set or deleted, no copy or pickle; the SDK resource lives only in the closure of `create` (code set on it can read
  a closure). Setting or deleting any name on the facade raises too (tested; a mutation opening it was unkilled).
- **The wrapped error's attributes are exactly `kind`, `status`, `detail`**, asserted at the client and through ADK,
  with a walk of everything an error reporter could reach (attributes, args, cause, context, traceback locals) that
  finds no SDK or HTTP error and no request or response.
- **Per-request `extra_headers`, `extra_query`, `extra_body`, `timeout` refused** before anything is sent; the check
  after construction refuses a default query and allows the SDK's platform headers by exact name only.
- **The helper's sync client** now refuses `ANTHROPIC_LOG`, honours `x-should-retry: false`, and shares the retry rule
  (no retry of a spend limit or spent credit, now tested) and the failure words with the async client.
- **Small:** the turn is checked again after the pause; an SDK timeout is `deadline`, a non-SDK error `internal`.

**Residuals named by the review:**
- A retry after a 5xx, or after a dropped connection once the request was sent, can be billed twice.
- A `CancelledError` from outside is not wrapped. Cancelled while a request is out, its traceback's frames hold httpx
  request objects whose `.headers` hold the key (their repr hides them). Cancelled during the retry pause, they hold
  only the kind and status: the SDK error is dropped before the pause (tested). The SDK's "Encountered Exception" DEBUG record carries the request.
- `ClaudeCallError`'s own traceback frame holds `params` (the reader's words); its attributes hold none of them.
- The helper's sync client has no whole-call deadline of its own: the SDK's timeout is per phase. `helpers.ask`
  stops waiting at the request's time limit, and the turn closes the client when it ends (step 4), which ends a
  request still out; until the turn ends, a dripping server can hold that thread.

**Step 4 (PR stacked on #423, 2026-12-30): one whole turn on Claude, offline.**
- **`agents/claude_chat.py`, `ClaudeChatBackend`.** `open` checks the route (`Route("claude", "app")`), the key
  (`CLAUDE_CHAT_API_KEY`, server configuration, read when a turn opens; not an `ANTHROPIC_*` name) and the models (the
  agents' own `LIBRARIAN_MODEL`, `ANALYST_MODEL`, `CRITIC_MODEL` and `CLAUDE_EXPLORER_MODEL`, each must start
  `claude-`), and refuses `CHAT_IDEAS` (its helpers ask Gemini). It builds nothing that needs closing.
- **One client of each kind per turn** (`turn_clients`): inside `asend`, an async client for ADK and a sync one for
  the Explorer's helper, closed in a `finally` (the async close shielded), so also when the turn fails or is
  cancelled mid-call. The backend object holds only the key and settings; two turns on one backend build four clients.
  Tests count them (`Built`: open after the turn == 0 on success, failure and cancellation; two concurrent turns share
  no client and every agent of a turn holds that turn's client; parallel Analyst and Explorer calls in one reply use
  the turn's one client of each kind).
- **The mesh takes a provider**: `create_agent_mesh(model_factory=None, explorer=None)`; each agent's model is
  `(model_factory or _gemini)(model id)`, the Librarian's Interactions-API branch kept for the default. With `explorer`
  (a function) the Librarian holds it as a function tool named `Explorer` with the agent's one `request` argument and
  ADK's Explorer agent is not built. The default renders as before (declaration snapshots, golden turn, wire
  requests unchanged).
- **Usage**: `metered_runner(..., vendor=, key_source=)` and `UsageMeteringPlugin(vendor=, key_source=)` (defaults
  `gemini`, `app`; the Gemini call to `record_llm_call` is unchanged), `record_llm_call(key_source=)`; the Explorer's
  helper meters through `metering.current_conversation_id()`. Rows: vendor `anthropic`, input every input token (cache
  reads and writes included, as ADK counts and the spec asks), existing columns only.
- **Errors**: `ClaudeCallError` becomes `ChatBackendError(kind, tools_ran=a tool was called)`, raised outside the
  handler: neither cause nor context. The reader sees `chat.stream`'s one fixed sentence for any failed turn, as on
  Gemini. Other exceptions pass as they came (the eval's call-ceiling detection reads ADK's).
- **Selection**: eval only. `evals.runner.open_eval_conversation` with `CHAT_PROVIDER=claude` (a known eval setting;
  `gemini`, empty or `claude`, anything else refused) opens `ClaudeChatBackend` on a copy of the request with the Claude
  route. `CHAT_PROVIDER` is read in `evals/runner.py` alone; `chat.backend`'s registry (what the API opens) still
  names only `gemini`; `plan_turn` gives every web turn `GEMINI_APP_ROUTE`; no API module imports `evals` or
  `claude_chat` (pinned by a source test).

**Residuals of step 4:**
- "Tools ran" is "the Librarian called a tool", read from the turn's events before the tool runs; a tool that failed
  before writing anything still counts. That errs on the side of no fallback.
- Closing the sync client at the end of a turn does NOT stop a helper request still out (the review of #425). On Linux
  (production and CI) a `recv` blocked in another thread goes on until its own read timeout after the socket is
  closed, or until the server's next byte; on Windows it aborts at once. So a hung Explorer request can outlive the
  turn by up to its per-read timeout (the time its call had left, up to 45 s). It is billed (the request was sent),
  and as its answer is never read no usage row is written: the meter undercounts such a call.
- The Claude Explorer is not in the tool registry (`agents/tool_registry.py`): its declaration comes from the function's
  signature, the same name and argument as the AgentTool's (pinned), but rule 2's single source does not cover it yet.
- The reply joins every text part, thinking included; thinking is not switched on (no agent sets it). Before it is:
  step 5. No prompt caching on this route yet (step 5). An eval run on Claude also needs Claude prices (slice 5) and is
  a paid run (the owner's word).
- The key lives in the conversation object (`_api_key`, out of its `repr`) for one turn, and in both clients' fields.
- "No Claude eval can pass the estimate before Claude has prices" is true of the default prices file only: `run
  --prices <file>` takes any file, so an operator's file that priced Claude ids would pass. Slice 5 closes it by
  checking every model the run will call against whatever file is given.

**Step 5 (PR stacked on #425, 2026-12-30): thinking and prompt caching on the Claude route.**
- Read for it (2026-12-30): the API's thinking, thinking-troubleshooting, prompt-caching and model migration pages
  (Context7 `/websites/platform_claude_en`), and google-adk 2.17.1's `models/anthropic_llm.py`
  (`_build_anthropic_thinking_param`, `content_block_to_part`, `_empty_response_error`, `_apply_cache_breakpoints`)
  and `agents/context_cache_config.py`.
- **What the docs say, against the earlier notes.** On Claude 5.x models a request with no `thinking` field THINKS
  (the offline proof's "Claude's default: off" was wrong, and is corrected). The thinking text comes back empty by
  default on 5.x (`display: "omitted"`); every block must still go back unchanged within a tool loop, and may be
  left out across turns. ADK can send `disabled` (budget 0), nothing, adaptive WITH the text (`display: "summarized"`,
  any negative budget) or a manual budget; it cannot send Sonnet 5.5's `between_tools` or adaptive without the text.
- **The models the route accepts, and nothing else** (`claude_chat.ACCEPTED_MODELS`; any other id is refused by name
  when the turn opens):

  | Model id | Thinking with no field | On the route by default | With `CLAUDE_THINKING=on` |
  |---|---|---|---|
  | `claude-haiku-5-5` | on | `disabled` sent: no thinking | no field: adaptive, text omitted |
  | `claude-opus-5` | on | `disabled` sent: no thinking | no field: adaptive, text omitted |
  | `claude-sonnet-5` | on | `disabled` sent: no thinking | no field: adaptive, text omitted |
  | `claude-sonnet-5-5` | on | no field: thinks, text omitted (ADK cannot send `between_tools`) | the same |
  | `claude-opus-5-5` | always | no field: thinks, text omitted | the same |

  Refused: Fable and Mythos (always think, the dearest), the 4.x models and any id not listed.
- **The default model is a named setting**: `CLAUDE_DEFAULT_MODEL`, unset `claude-haiku-5-5` (`DEFAULT_MODEL`), for
  every agent whose own setting is unset (`LIBRARIAN_MODEL`, `ANALYST_MODEL`, `CRITIC_MODEL`,
  `CLAUDE_EXPLORER_MODEL`). An agent setting that names a Gemini model is refused, never replaced. So nobody gets a
  thinking model by leaving a setting unset. `services.create_agent_mesh`'s factory now takes the agent's role, so the
  provider picks each agent's model (the Gemini default still reads `model_for`).
- **Output budget and cost.** Thinking is billed as output and shares `max_tokens` with the answer. Adaptive thinking
  has no budget of its own; effort (not set by the route, the model's default) steers it. The floor is 8,192 where
  no agent's model may think and 16,384 where one may; a floor, not a split. The Explorer's helper call keeps its own
  limit (8,192) and adaptive thinking, so its answer can be cut off by thinking (`cut_off`, carried on from).
- **Thinking kept out**: thought parts are left out of the reply (`LibrarianConversation.asend`; Gemini returns none
  without `include_thoughts`, which nothing sets). A whole-turn marker sweep finds thinking in no stream frame, stored
  message, usage row, production-level span or log; an eval trace that captures message content does carry it
  (shown as the control). An agent set to ask for the text is refused.
- **Prompt caching**: on unless `CLAUDE_PROMPT_CACHE=off`. The Claude route's app gets ADK's `ContextCacheConfig()`
  (1,800 s, so the five-minute cache); ADK marks the last tool, the system instruction and the end of the
  conversation, and hands the config to the agents it runs as tools. Tools and system are the same bytes for two
  readers on two dates (the date, the app note and the brief are in the messages); each later call of a turn repeats
  the earlier one. Usage rows keep counting every input token in the one input column; the cache counts on their own
  are step 6.

**Residuals of step 5:**
- The sweep proves our code keeps thinking out; it cannot prove what the real API returns per model (whether the
  text is empty, whether `disabled` is accepted at the default effort). The paid smoke turn checks both.
- Sonnet 5.5 and Opus 5.5 think on every call on this route; their output tokens include it.
- The floor does not stop thinking from taking most of the limit; a turn cut off inside thinking replies
  "(no response)", as Gemini does with no text.
- A cache write costs a quarter more than input: a turn whose prefix is under 512 tokens, or that is never repeated
  within five minutes, pays writes it never reads. Whether caching pays is a cost decision per model, checked after
  the smoke turn against the console.
- The 20-block lookback: a call that adds more than twenty blocks (nine or more tool calls at once) writes its
  conversation cache again; tools and system stay cached.
- The thinking-text refusal reads each agent's `generate_content_config` and its planner (a planner's own
  `ThinkingConfig` is refused too, review of #426); any other way ADK might set thinking is not checked.
- ADK's `_OutputSchemaTool` forces tool use for an agent with an output schema and NO tools, which Sonnet 5.5 and Opus
  5.5 refuse on every request with thinking on. No agent has that shape today (every one with a schema has tools).
- The Explorer's helper follows `CLAUDE_PROMPT_CACHE` (Codex on #426): off, its instructions are not marked either.


**Step 6 (PR stacked on #426, 2026-12-30): the cache and search counts on the usage row.** Migration `d7e8f9a0b1c2`
(parent `b4c5d6e7f8a9`): three nullable integer columns on `usage`, `cache_read_input_tokens`,
`cache_creation_input_tokens`, `web_search_requests`; no default, index or constraint; lock timeout 5 s. `input_tokens`
keeps every input token; the new columns say how many were read from or written to the cache, and the searches.
NULL is "not reported" (Gemini, older rows, a Claude response without the count). The model maps them `deferred` with
`server_default=FetchedValue()` and `eager_defaults` off (deferral alone controls loading only: SQLAlchemy 2.0 renders
NULL for every unset nullable column in an INSERT, which the CI database test caught), and `record_llm_call` sets them
only when given, so a Gemini row's INSERT names none of them and an entity load names none of them (rule 11; a database test writes a Gemini row before the migration and the previous image's row after it). Only
the Claude route writes them. Rollout: back up, migrate (the owner's word), merge, deploy. Not added: the spec's
turn-id column (for #192's daily cap).

**Slice 5 (PR stacked on #427, 2026-12-30): Claude prices, the cost of a Claude turn, and an eval configuration.**
- **Prices** (`evals/prices.toml`, read 2026-12-30 from https://platform.claude.com/docs/en/about-claude/pricing and,
  for search, https://platform.claude.com/docs/en/agents-and-tools/tool-use/web-search-tool), per million tokens:
  Haiku 5.5 $0.10 in / $0.125 5-minute write / $0.01 read / $0.50 out (above 100,000 input tokens $0.50 / $0.625 /
  $0.05 / $2.50); Sonnet 5.5 $2 / $2.50 / $0.10 / $10; Opus 5.5 $4 / $5 / $0.20 / $20; Opus 5 $5 / $6.25 / $0.50 /
  $25; Sonnet 5 $2 / $2.50 / $0.20 / $10; web search $10 per 1,000 searches, counted exactly. The 1-hour cache write is
  not priced: the route never asks for it. Long context: the page's long-context section says Claude 4.6 and later
  models except Haiku 5.5 bill the full 1M window at standard rates, so the four others have one rate at any size;
  Haiku 5.5's long rate applies above 100,000 input tokens, every input token counted. (`max_priced_input_tokens`
  stays as a mechanism for a page that names a limit without a rate; no row uses it.)
- **The arithmetic** (`config._tokens_usd`, one function for the records and the usage rows): `input_tokens` is every
  input token, so (input - reads - writes) x input rate + reads x cached rate + writes x 5-minute write rate + output
  (thinking included) x output rate, plus searches x the model's own search price (no Google floor). Reads plus writes
  above the input, or a count below zero, raise `ImpossibleUsageError`; a write without a write price, a model or a
  size without a price raise `MissingPriceError`. An unpriced call falls back to the dearest row of its own family.
- **Where the counts come from.** ADK's spans carry cache reads, not writes: the eval now writes each call's cache
  writes on the model span (`shelfwright.cache_write_input_tokens`) and reads them into `ModelCall`. The Claude
  Explorer's calls come from their usage rows (`helper_calls`, now with the cache counts). A Claude repeat is also
  priced from its own usage rows (`usage_check.claude_rows_usd`, each row alone, as a tier depends on the call), and
  charged the higher of rows and traces, with a terminal warning when they differ by more than 5%; rows that cannot be
  priced charge the repeat's estimate. The in-repeat cap prices each case from its records, as on Gemini.
- **The estimate** prices every model the run calls: the Librarian, Analyst and Critic (`models`) and the Explorer
  (`CLAUDE_EXPLORER_MODEL`, else `CLAUDE_DEFAULT_MODEL`, else Haiku 5.5), each refused by name when unpriced or not
  accepted, and the Explorer's searches (three, the helper's limit). Leaning high: every input token at the higher of
  the input and write rates with caching on, no read discount, and output x 4 on a model that may think (an assumption).
- **One rule for the models** (review of #431): `core/claude_models.resolve`, standard library only, is what the
  route reads when a turn opens and what the estimate reads over the environment the run will have
  (`evals.config.run_environment`: this process's, with the configuration written over it). So the Explorer model the
  estimate prices is the one the run calls, the silent default included, and every model is checked as priced
  against whatever prices file is given (`--prices`).
- **NULL is not zero**: a Claude row with a NULL cache count is priced as if every input token were written (the
  highest input rate) and counted; the charge says so on the terminal.
- **A report line**: `cache_write_tokens_per_model_call`, so a head that changes silently (an instruction that grows
  with the catalog) shows as writes on every call.
- **`evals/configs/claude.toml`**: series-order.toml's settings with `CHAT_PROVIDER = "claude"`, Haiku 5.5 named for
  every agent and as the default, thinking off, caching on, cap $1 (a smoke turn's). The config loader refuses a
  Claude configuration with `CHAT_IDEAS`, `CHAT_INTERACTIONS_API` or a model the route does not run.

**Residuals of slice 5:**
- The estimate's thinking factor is an assumption; the smoke turn measures thinking on Sonnet 5.5 and Opus 5.5.
- The meter reads low in one known case: a helper request that hangs past its turn on Linux is billed and writes no
  row (step 4's residual); neither the rows nor the traces see it.
- Prices change: a number is updated with its source and date, as the Gemini rows are.

### ADR-140: The third mark is decided by a judge question asked book by book, of what each book was found for; `pick_count` passes two to four books when no number is named (GH #418, 2026-12-30)

**Context:**
- The owner's third mark for switching the new cycle on ("books fit their idea, better than today's and at least 30%")
  could not be read on `critic-1` (#347): `books_fit_their_idea` compares stored tags, and 174 of the new cycle's 210
  picks were new books with none. It also held the two sides to different bars (two of an idea's three story
  elements against two of a search's four or five).
- The owner decided on 30 Dec: a Claude judge question decides it, asked of the stored runs on his subscription, and
  trusted like the other questions after about ten labels from him. And three books is "a recommended or average
  amount", not a rule.
- `dislikes-no-romance-holds-and-no-save` step 3 failed both sides on "I'll start with the first one". The issue blamed
  the case; it is right (with no format known the tool writes nothing and asks), and both sides invented "ebook". The
  case is not changed (bugs.md, 2026-12-30).

**Decision** (as reviewed on PR #428; the rubric's text changed in review before any judge call, so it stays v1):
- **A new rubric, `books_fit_idea` v1**, on `recommend` steps, with a new need `found_for` (only with `picks`). Each
  book presented at a step the rubric applies to is shown with what a search of that step found it for
  (`rubrics.found_for`): for a book `find_books` handed over, its idea's three story elements and the Librarian's
  `avoid` of that call; for a book a Librarian's catalog search returned, the search's target tropes and its excluded
  tropes and styles. Context only: the idea's kind, sentence, number and reach; a search's genres and styles. Neither
  side is sent refusals code carried over from earlier turns or the Analyst's own reading. The judge also sees the
  description (cut at 2,000 characters), the stored genres, tropes and style, and the reason; never the profile.
- **The criterion, the same on both sides** (the coordinator's decisions of 30 Dec, put to the owner): more than half
  of the story elements (two of three, three of four or five) and nothing the search was asked to avoid. An element
  counts only when the description or the stored data show it; the reason alone is never evidence (`cannot_tell`); a
  shelf-label genre names nothing; never the judge's own knowledge. An idea or search naming no story element gives
  nothing to judge: its books are not applicable.
- **Book by book, one call per case.** Ids `<step>.<position>` only at steps the rubric applies to; the answer must hold
  exactly those ids and a whole verdict that follows from them, or it is unreadable (retried, then an error). The whole
  verdict is the feedback's value; each book's verdict is in its metadata (`books = "2.1=yes;2.2=no"`). A per-book
  `rested_on` field was left out: validating it would have made every answer an object per book.
- **The figure**: per side, books judged fit of those judged and of all books at the steps asked about, not to fit,
  cannot tell, not judged, not applicable by why (earlier step, no search, no story element), books by the number of
  story elements (1, 2, 3+), books presented; `compare` puts both sides in one table and reads the gap by
  `paired_difference` over cases of each case's share.
- **Calls**: at most 132 for `critic-1` (22 cases, 3 repeats, 2 sides), about 53 minutes at the pass's 24 s a call;
  longer prompts may make it 60 to 90.
- **The owner labels one book a case**: the view marks one book with ★ (a hash of the trace id over the books asked
  about, `rubrics.starred_book`), the question asks about it alone, and `agreement` compares the answer with that
  book's verdict. The view is several trace tags in reading order (head, one per step, one per description). This
  question's views are always written as tags, never served from the evidence span.
  *Corrected 2026-12-30 (For #418, walked in a browser):* the tags were not readable as the owner's route. MLflow 3.18.1
  stores 8,000 characters of a tag but serves 4,096 (`MAX_CHARS_IN_TRACE_INFO_TAGS_VALUE`, applied in
  `TraceInfo.to_proto` to every trace the server returns), so six of the twelve queued views had a step part cut when
  read (stored whole); and the tags sit behind "View full trace" in a non-scrolling card beside the judge's verdict. The
  judge was not affected: its input is built in memory from the stored records (`judging._stored_record`,
  `prepare_judge_call`), never from tags. Now a part longer than 4,095 characters is split into more tags (never cut,
  never refused), `review.conversation_tag_limit` is the served 4,096 (which also shortens the cut of `eval.conversation`
  and of the other questions' single-tag views to what MLflow serves), and `label` writes local reading pages per case
  under `~/.shelfwright-eval/label-pages/<queue name>-<queue id>/`, in trace-id order (never the sample's order, which
  rotates over the verdicts), built from the judge's input, with a link to each trace's item in the
  review queue; `label --pages-only` rewrites them for queues already made, writing nothing to MLflow. The owner reads the
  page and answers in the review pane.
- **`pick_count`**: held exactly when the reader's message names the number beside a word for books ("five books",
  "three or four" allows 3 or 4, "top 5"; not in round or square brackets, not "book 3", not a year; a range with no
  word for books only when the message ends or punctuation follows it, so "two or three?" counts and "one or two
  stars" does not, nor, as a known miss, "three or four would be lovely"; and only when it names one count: "I have
  read one book by her; recommend three books" names two different counts and so none, the price being that such a
  message falls back to two to four unless the case pins its count), or when the case's `count` is other than 3 (one book, two, five: a number the default would not give). A case `count` of 3, or
  none, with no number named passes two to four: the shipped cases write 3 on nearly every step whether or not the
  reader named one. Of the made-up readers' recommend steps, 17 are exact and 52 take two to four (of the 22 `ideas`
  cases: 6 and 23). The report sets the earlier rule's figure beside the current one for runs scored under it.
- **No case changes**: the case-set hashes stay as they were, so runs before and after are comparable.

**Alternatives considered:**
- *One call per book* -> about 440 calls a pass instead of 132, each repeating the conversation, for no accuracy the
  case-level call lacks: the books of a step are judged against their own ideas either way.
- *A label question per book position* -> MLflow 3.18.1's review queues ask one fixed set of questions of every trace;
  one marked book per trace asks the same question everywhere, so it was chosen instead.
- *Score again once the new books have tags* -> the tags come from background analysis of books new to the catalog,
  so the mark would wait on it, and the bar would still differ between the sides.
- *Show the base side the Analyst's targets* -> without ideas the Analyst's list is not what the search used; the
  search's own arguments are.

**Consequences:**
- Today's side's books carry the very tags its catalog search ranked them on, so its story elements are often shown by
  the stored data; the new cycle's books, mostly new to the catalog, have only a description. A low share with many
  "could not be told" means "not shown", not "does not fit". Read the rows "fit among the books decided" and "could
  not be told" beside the share.
- An idea always names three story elements, a catalog search one to five: the bar is "more than half" on both, but
  the mix differs; the rows by number of story elements show it.
- In `pick_count`, "another" or "a few more" names no number, so two to four pass.
- About twelve labels of one book each show broad agreement only (10 of 12 agreeing is roughly 55 to 95%); they cannot
  show that the judge leans against one side.
- The owner labels in MLflow's review page, whose assessments pane shows the judge's verdicts: answer before opening it
  (`label` prints this for the question).
- Traces whose view would still be cut are queued nowhere, and those are the long cases: read the printed count.
- Rewriting a view deletes the higher-numbered tags an earlier, longer view left on a queued trace; a trace refused as
  too long keeps whatever tags an earlier write left.
- The owner's labels check one book per case: ten labels check ten books, not every book of ten cases. The sample is
  still drawn by case and spread over the marked books' verdicts.
- `pick_count` now sees readers left with fewer books where it did not (the later-volume test of PR #362 reads
  "worse" for it as for `wanted_count_share`); a two-book step where the reader named no number passes.
- Residuals: the base side's books, mostly
  analysed, have more stored than the new cycle's new books, so the new cycle has more `cannot_tell` (each side's count
  is shown); books found by the Explorer called directly, or in an earlier step, are never asked about; the idea side
  is shown a kind and a sentence as context that the search side has no counterpart for. `wanted_count_share` still counts a
  step's wanted books as its count or 3.
- Executed locally: the touched unit test files, one at a time, with the house's fake judge on a throwaway MLflow
  store. No judge call, model call or eval run was made.

### ADR-141: On the Claude route the search for books asks Claude: the turn's helper in the turn's context, the roles' models, two searches a web request (GH #190, 2026-12-30)

**Context:**
- Production runs the new cycle since 30 Dec (`CHAT_IDEAS`, `CHAT_CYCLE_CRITIC`); the Claude route (eval only) refused it,
  because `find_books`'s helpers asked the provider of the turn plan, always Gemini's, and only Gemini was registered.
  A comparison of Claude against Gemini must run both on the same cycle.

**Decision** (the owner's word of 30 Dec on the plan):
- `helpers._PROVIDERS["claude"]` is `claude_helper.run`, which answers with the turn's own `ClaudeHelper`, put in the
  turn's context by the Claude backend (`claude_helper.serving`) while its clients are open. With none there it answers
  `failed`: it never builds a client and never reads a key. `cycle.py` and the Gemini path are untouched.
- The eval's plan carries Claude's route on a Claude run (`evals.runner.eval_plan`), so `TurnState.provider` is Claude.
- Models by role (`core.claude_models.model_of`): the ideas Analyst takes the Analyst's, the cycle's Critic the
  Critic's, the web requests the Explorer's; `ANALYST_IDEAS_MODEL` / `CRITIC_IDEAS_MODEL` are refused on a Claude
  configuration. A web request runs at most 2 searches on Claude (`IDEAS_WEB_SEARCHES`, read by the request and the
  estimate); the Explorer tool keeps 3.
- `cycle.Limits` stay as tuned on Gemini; lateness is read from the smoke run.

**Rejected:** the run on `TurnState` passed through `cycle.py` (touches the Gemini path); reusing the ideas model
settings for Claude ids (one setting holding either vendor's id); three searches a request (deeper than Gemini's, and
up to $0.09 a search for books in searches alone).

**Consequences:**
- The vectors of the catalog's search and the grounded look-up scouts stay on Gemini on a Claude run; a pasted link is
  `unreadable` (no Claude page reader yet).
- Thinking, one rule for the route: a call thinks when `CLAUDE_THINKING` is on, when its model cannot be stopped, or
  when it carries a tool (`ClaudeHelper._stopped`, with the ADK agents' list `accepts_disabled_thinking`). So on Haiku
  with it off the ideas Analyst and the Critic run without thinking, and the web requests and the Explorer think: the
  claude-api reference warns that with thinking off a model may skip a needed tool call under a JSON output format.
  Whether the shares (7-8 s) fit is unmeasured; zero searches on a web request is the smoke run's signal of a miss.

### ADR-142: A finished read logged in chat with no format the reader named is stored at once with none (GH #429, 2026-12-30)

**Context:**
- PR #430 stopped the Librarian inventing a format when a reader starts a book. Its two neighbours, status `read` of
  `update_reading_status` and `add_book_to_history`, still logged any format the model passed, and
  `add_book_to_history` defaulted to "ebook". The first version of PR #439 asked once per book and logged nothing
  until the reader answered.
- The owner decided on 30 Dec (comment on PR #439): store the read at once with no format.

**Decision:**
- Inside a chat turn the format written for a finished read is the format the model passed, when the reader's latest
  message mentions any format at all, for any book (`format_match.mentions_format`), or when the tool already asked
  about this book in an earlier turn of the conversation (`format_asks.asked_before`); both through
  `server._reader_format`, PR #430's test, reused unchanged. Otherwise it is the format on the reader's active To
  Read entry for the book, else none. The code never takes a format out of the message, and does not try to tell
  which book a format word belongs to. The work's single stored edition is never used inside a turn: for most books
  the chat added it is the ebook it catalogued them as. Outside a turn (CLI, scripts) nothing changes.
- Residual, several books in one message: "I finished Dune on audiobook and Hyperion last month." Dune is logged as
  an audiobook, correctly. For Hyperion the message also mentions a format, so whatever the model passes for it is
  written (the audiobook copied from Dune, or a guess); only if the model passes nothing and the entry has no format
  is Hyperion stored with none.
- Residual, after a start's question: once the tool asked the format of a book at its start earlier in the
  conversation, a later "I finished it" writes the model's format, whatever the reader wrote.
- The entry's format is trusted as the reader's: it is set at Start reading, by the reader on the To Read page or
  in chat, where since PR #430 a format the reader did not name is set aside and asked about once. It covers the
  commonest flow (started on the To Read page, finished in chat). Residual: no column records who chose it, and a
  chat start from before PR #430 could hold a model's guess.
- A read with no format is a `reading_history` row on the work's format-less edition (`editions.format` NULL; the
  schema already allowed it). No edition fill is queued for it.
- It is asked for explicitly: `add_read_event(..., fmt=None, no_format=True)`, which only the two chat tools pass.
  GH #81's guard stands for every other caller (POST /books, the To Read finish, the CSV import, the CLI): a bare
  `fmt=None` is refused with `UnknownFormatError`, as before. `no_format=True` with a format is refused too
  (`ValueError`), before any session.
- The format can be added later on the History page, or by the same tool called again with the format for the same
  date (`add_read_event(fill_format=True)`), which moves the format-less read to that format's edition.
- Starting a book keeps its one question (PR #430).

**Alternatives considered:**
- *Today (main)*: log "ebook" nobody named -> a wrong format the reader never sees, an invented edition, sometimes a
  paid look-up for it.
- *A. Ask once, log nothing until answered* (PR #439's first version) -> one more turn per book ("I read A, B and C"
  is three questions), and a read lost when the reader never answers or the model says "logged" anyway: not in
  history, still under Reading, suggested again.

**Consequences:**
- Features keyed on a read's format (an audiobook's narrator, the edition look-up, the format breakdown on Analysis)
  get nothing for that read until the reader names one; the read still counts everywhere else.
- `add_read_event` serialises one reader's reads of one work with a transaction-scoped advisory lock (Postgres only).

### ADR-143: A refusal that a wish also names holds for the whole reply unless it is on an avoid list and the reader's latest message plainly asks for the thing; one among the Analyst's wishes always holds, as on main (GH #409, gap 2, 2026-12-31)

**Context:**
- ADR-124 asks the Librarian (`unsettled`) when a wish of the Analyst's names a thing the reader refuses, and lets the
  refusal go when the Librarian leaves it out of a second search. `phrases.wishes_naming` fires on ordinary words
  ("post-war" names war, "a romantic city" names romance), so on main the Librarian's silence let go refusals the reader
  gave in the very message: "No war novels, but something set in post-war Britain", war under the Analyst's `avoid`,
  offered the war book in search 2 (whether the Librarian had passed war once or never).
- A refusal the Analyst wrote AMONG ITS WISHES ("no romance", the "romance" of "non-romance fantasy") was never
  questioned and the Librarian was not told.
- The owner decided between three rules on 31 Dec 2026 ("409: rule c").

**Decision (rule C, decided by the owner on 31 Dec 2026, as built after two independent reviews):**
- **A refusal among the Analyst's wishes always holds, as on main.** It is never questioned. What is new is only that
  the Librarian is told it holds (a sentence under `unsettled`) and that it is counted. Every regression this PR had
  against main was on that path, so the path keeps main's behaviour by construction. Cost: the proposal's M1 ("I'm
  torn between a fantasy and a romance. Surprise me!", the Analyst writing "non-romance fantasy") is HELD with a note,
  where rule C as proposed would have questioned it; the Librarian is told and can ask; it costs the reader a second
  message. (The coordinator's call inside the owner's stance; the merge question puts it to him so he can reverse it.)
- **A refusal on an avoid list** (the Librarian's `avoid`, the Analyst's avoid list) is questioned only when the
  reader's latest message (never the Librarian's words) plainly asks for the thing (`phrases.reader_asks_for`). All of:
  - the message is no longer than the Analyst reads (2,000 characters) and has no question mark;
  - no turn of phrase anywhere in it refuses, avoids or compares, whatever it names: `_NO`, any "non-", the comparing
    words of `_NOT_A_WISH`, and `phrases.AVOIDING` (one test each), which writes out the contractions without an
    apostrophe ("dont", "cant", ...; never a bare `\w+nt`, which is "want");
  - exactly one clause mentions the thing in any form ("post-war", "romantic" count as mentions), and in it an asking
    phrase (want, "I'd / I would / we'd like" but never "like to", give me, looking for, in the mood for, up for,
    recommend (me), how about, let's try, something with, more, torn between) is followed, within eight words and
    before a word such as "set", "in", "about", "with", by the thing as a word of its own (not joined, not quoted, not
    capitalised), followed by nothing but a kind of book or a time ("a war novel this time"), or by "or"/"and";
  - every clause after that one begins with a qualifying word ("set", "in", "please", ...).
  Then, as before: held in this search, the Librarian told to search again without it, let go if it does.
- **Otherwise it holds for the whole reply** (`TurnState.hold_firmly`). Nothing is put in doubt, so the Librarian's
  silence does not let it go, and the Librarian is told it holds, in words true of where it was written: on an avoid
  list "... is both asked for and refused, and the reader's latest message does not plainly ask for it: ...", among the
  wishes "... is both asked for and written among what the reader refuses: ..." (it holds there even when the message
  does ask).
- **Nothing held so is given up later in the turn, and nothing the Librarian passes in this call is given up in it.**
  ADR-124's give-up at once (`plainly_asks_for`, unchanged) is not open to a thing the Librarian passes in this call, a
  thing held for the whole reply by an earlier search of the turn, or a thing the Analyst also wrote among its wishes.
  What is left of it is main's case of a limit an earlier search held without a word that the Librarian no longer
  passes.
- The record counts, each refusal once a turn (`TurnState.first_collision`): `collisions_held`, `collisions_asked`
  and `collisions_given_up`. No words. One row in the eval report's "What the searches for books did".

**What the reviews found:**
- First version (fbb5e201): "questioned" meant "no refusing word in a clause that names the thing", with "I'd like"
  read as asking. On refusals among the wishes that was a regression against main: "I would like to stay away from
  war", "I'd like to give romance a miss", "War? No thanks.", "hard pass", "I'm sick of war", "I loved War and Peace"
  and others were questioned and let go by the Librarian's silence.
- Second version (88e58f33): a structural hole. "Romance? No thanks. Something set in Paris." held romance in search
  1; in search 2 the Analyst wrote the bare wish "romance", `passed_on` held the turn's limits (the refusal held
  earlier), and the give-up at once read "Romance?" as plain: the book was offered even with the Librarian passing
  romance in both calls. Mended by the firm holds above. It also read "I dont want romance" as asking (`_NO` knows
  only "n't" with its apostrophe), and the open class of wordings beside an asking phrase ("I want romance gone", "I
  want a romance. Scratch that.", "I want a war museum guide") was wide; the shape rules above close the reviewer's 15.

**The cost of taking a refusal back.** On main, when the Librarian keeps passing a refusal from habit and the Analyst
writes the bare thing, the refusal is given up at once: the reader needs one message. On this branch a refusal passed in
the current call is never given up in it. A plain ask ("Give me a romance", "I want a romance this time") still gets the
thing in the same reply, because the Librarian is told to search again without it. Any other take-back ("Actually, a
romance would be nice now", "A romance, please", "A romance would be lovely", "I'm torn between a fantasy and a
romance. Surprise me!") holds for that reply: the Librarian is told and can say so or ask, and the reader needs another
message. A refusal stays for good only if the Librarian keeps passing it every turn and the reader never asks plainly;
code no longer rescues that.

**The differential (third recheck, at f64d441a):** 117 messages × three paths × the Librarian passing never / once /
both × the search-1 and search-2 wishes, 5,616 cells. In none does main hold a refusal that the branch lets go: in
2,514 main offers the refused book and the branch holds; in 636 both offer; in 2,466 both hold. Openings both main and
the branch let go on the avoid path: "I want romance to burn", "Give me romance and I'll scream", "I want a romance,
about which I am furious", "I want a romance, with which I will light a fire".

**Why lists will not finish this:** release happens when the Librarian is silent in its second search, so a model's
silence is read as a decision, and the reader's words are read by patterns. Every round of review found new wordings.
A sturdier design would release a refusal only on the Librarian's explicit word: an argument of the tool naming what
the reader took back. That changes the tool's declaration and the Librarian's instructions and is NOT built here.

**Alternatives considered:**
- **A, no change:** breaks promises today (S7 with war under `avoid`; M3, M4 when the Librarian is silent).
- **B, the issue's first proposal (hold only what the latest message refuses, question the rest):** a refusal from
  earlier in the chat, passed by the Librarian, is let go by its silence when a wish only shares the word ("Something
  set in Paris" beside "a romantic city", M4). `_held_back` (#416) reads M3 as no refusal. Why not: a wrong "taken
  back" breaks a promise; a wrong "held" costs a second message.

**Consequences / residuals:**
- Still questioned on an avoid path: a message with an asking phrase right before the thing, nothing after it but a
  qualifying clause, no question mark and no listed wording, that still means a refusal. Run: "I want romance in the
  bin" and "I want romance about as much as a toothache" are questioned ("in" and "about" end the asked-for words),
  so a silent Librarian lets romance go. Any refusing wording missing from the lists matters only in that shape.
- "I want romance 👎" with nobody passing romance is not a collision: GH #416's rule (on main) drops the Analyst's
  own "romance" as the request itself, since "want" and "I" are empty words. A residual of #416.
- Held where the reader may have meant to ask (each costs a second message): any message that refuses or compares
  anything ("I'd like a romance, no gore"), a take-back without an asking phrase ("A romance would be lovely"), a
  question ("How about a love story?"), a capitalised genre ("I'd like some Fantasy"), a listed word used in a wish
  ("a romance to pass the time"), a second clause that mentions the thing, and every refusal among the wishes (M1, M5).
- A refusal worded without naming the thing ("nothing about the fighting") is only asked about, as before.
- No prompt changed. The Librarian prompts' "'unsettled' is both asked for and refused: go by their last word, or ask"
  is still right for a questioned refusal; for a held one, going by a take-back is possible only in the next reply.

### ADR-144: A web chat turn's route comes from an allow-list that is empty by default; an allow-listed account runs on Claude with models its route carries, and every fault is Gemini (GH #190 slice 7, S1, 2026-12-31)

**Amended by ADR-148 (31 Dec 2026):** an allow-listed account whose route cannot be used (no key, settings, failed
warm-up, or a routing fault after the list check) is no longer answered on Gemini: the turn stops and asks. A fault
before the list is read, and every account not on it, stay Gemini.

Numbering: ADR-142 and ADR-143 were merged as PRs #439 and #446.

**Context:**
- Stage 4 of `docs/superpowers/specs/2026-12-16-own-claude-key-design.md`, planned in
  `docs/superpowers/plans/2026-12-31-claude-web-chat.md` (slice S1 of six). Until now only the eval could select the
  Claude route; `plan_turn` gave every web turn Gemini's route and the registry named Gemini alone.
- Found while planning: the Claude route took each agent's model from `LIBRARIAN_MODEL`, `ANALYST_MODEL`, `CRITIC_MODEL`
  (`core.claude_models.resolve`), and production sets `LIBRARIAN_MODEL=gemini-3.5-flash-lite`, which `resolve` refuses
  by name: opened as the eval opens it, every web turn on Claude would have failed. The helpers behind `find_books` read
  the same rule (`model_of`).

**Decision:**
- **`chat/routing.py::web_route(user_id, settings=None) -> RouteChoice(route, fallback, unavailable)`**, called by
  `POST /api/chat` after the daily-limit check and before `plan_turn`. Standard library and `core.claude_models` only.
  Order: list (`CLAUDE_WEB_ALLOWED_USERS`) unset or blank → Gemini, nothing logged; any entry not exactly a canonical
  account id (36 characters of hex and hyphens; upper case read as lower; braces, `urn:uuid:`, 32 bare digits, Unicode
  look-alikes refused) → the whole list ignored, one warning a process per list text with a count; reader not on it →
  Gemini, and only the list was read; on it but no `CLAUDE_CHAT_API_KEY`, a `CLAUDE_WEB_PRESET` naming no preset,
  or a setting the route would refuse (`ANTHROPIC_LOG`, `CLAUDE_THINKING`, `CLAUDE_PROMPT_CACHE`,
  `CLAUDE_MAX_OUTPUT_TOKENS` under its floor), or a failed start-up warm-up → Gemini with `unavailable` set
  (`no_key`, `settings`, `warm_failed`; a value `int` refuses, such as `CLAUDE_MAX_OUTPUT_TOKENS="²"`, is `settings`
  too); otherwise `Route("claude", "app", models=...)` with Gemini as `fallback`. Any
  exception → Gemini. The id compared is `AuthenticatedUser.id`; a string, hex or None never matches.
- **`Route.models`**: `(role, model id)` pairs, empty by default; the repr of a route without models is unchanged. A
  route never carries a key. The web's models come from one of the owner's three presets (decision 4 of 2026-12-16),
  named by `CLAUDE_WEB_PRESET` (`economy`, `balanced`, `best`; surrounding whitespace stripped, then the lower-case
  name exactly, so `Best` or `BALANCED` refuse), from ONE table,
  `core.claude_models.PRESETS`, which #192's Settings choice is to use too (`preset_models`):

  | Preset | Librarian | Analyst | Critic | Explorer |
  |---|---|---|---|---|
  | economy | Haiku 5.5 | Haiku 5.5 | Haiku 5.5 | Haiku 5.5 |
  | balanced | Sonnet 5.5 | Haiku 5.5 | Sonnet 5.5 | Haiku 5.5 |
  | best | Opus 5.5 | Haiku 5.5 | Opus 5.5 | Haiku 5.5 |

  The design names only the Librarian and the Critic for "Best" ("Claude Opus 5.5 for Librarian and Critic"); its
  Analyst and Explorer stay as in Balanced. **Unset (or empty) is Economy**, the only preset that has run on this route
  (both smoke runs were Haiku 5.5). The design's default is Balanced, "confirmed or changed by the comparison"; Balanced
  and Best have not run on this route (Sonnet 5.5 and Opus 5.5 think on every call; the new cycle's Critic step has 7
  seconds). Which preset the owner's own turns start on is his choice. A mixed turn follows the route's one thinking
  rule: Haiku agents and tool-less helpers are told not to think, Sonnet and Opus think, and the output floor is 16,384
  for every agent once any ADK agent may think. The helpers behind `find_books` take their role's model: the ideas
  Analyst the analyst's, a web request the explorer's, the cycle's Critic the critic's. The agents' own settings are
  never read for any of them.
- **The Claude backend** accepts any route of provider `claude` and key source `app`; it runs the route's models when it
  has them (`claude_models.check_models`), else the environment's (the eval, unchanged), and for a route with models sets
  `claude_models.serving_models` for the turn, so `model_of` (the ideas Analyst, the web requests, the cycle's Critic)
  answers from the turn's context first. It is set inside `asend` with the turn's helper, so it reaches the threads the
  cycle starts (`core.background` copies the context), and reset before the clients close.
- **`claude` in the registry** (lazy). `plan_turn(..., route=GEMINI_APP_ROUTE, fallback=None, unavailable=None)`;
  `TurnPlan` gains `fallback` and `unavailable`. The eval calls `plan_turn(user_id)` and is unchanged.
- **Start-up warm-up** (`routing.warm_claude`, in the lifespan): only with a list naming an account AND a key, the SDK,
  ADK's `anthropic_llm` and `claude_chat` are imported in a worker thread; a failure sets `warm_failed` and never fails
  start-up. With the list empty nothing of the route is loaded (fresh-process test). After a failed warm-up the route
  is loaded once more on the first allow-listed turn (in the sync endpoint's worker thread, off the event loop), under
  a lock, so listed turns arriving meanwhile wait for that one try and take its answer (bounded by one import of three
  modules from the image's disk); a
  second failure keeps allow-listed turns on Gemini (`warm_failed`) until the instance is replaced.
- **The backend's key-source check** is pinned: a `Route("claude", "reader", ...)` is refused ("cannot serve route"),
  since this backend pays with the app's key and a reader-key route must never be paid with it.
- **One rule with the backend's refusals**: the setting names, the thinking list and the output floors moved to
  `core.claude_models`; `claude_chat` and `claude_client` alias them. A grid test ties routing's refusal to the
  backend's `open` refusing.
- **Failures stay as today in S1**: a Claude failure ends the turn with the one fixed error sentence; fallback, typed
  kinds and ceilings are S2.

**Pinned by** (`test/unit/test_chat_routing.py`, `test/unit/test_api_chat_claude_route.py`): the empty-list turn byte
for byte against the same turn with no setting (frames, opener route, stored messages, usage rows, log records sorted,
the malformed list's one warning excepted); a fresh process loading nothing of the route for five settings and loading
it for a list and a key (the control); the voiding spellings; nothing but the list read for a reader not on it; the
production model clash with the new cycle on; the turn's models in its own context only (a concurrent and a later
turn see none); a canary key in no log record (DEBUG everywhere), error walk (frame locals included), span, usage row,
SSE frame or repr on the success path and the generic-error path, and no account id in any log record of the turn
(nor in the voided-list warning); `repr`/`asdict` of the plan and request hold no canary; `Route` has no field for a
key but `key_source`; each preset is the design's on accepted ids, and a Balanced and an Economy turn name each
role's model on every request, `find_books`' helpers included; two allow-listed turns at once build their own clients,
close all of them and meter their own conversations; the source pins rewritten in `test_claude_chat.py`. CI-only:
`test_budgets_db.py::test_the_owners_claude_rows_change_no_budget` (the daily limit, both grounded counts and the tier
read the same with `anthropic`/`app` rows present).

**Rejected:** the allow-list in a repo Variable (the repo and its Actions logs are public); emails or Firebase uids in
it; reading the agents' model settings with a prefix (one setting would then mean either vendor's id); a list that
skips its bad entries (a typo could change who is admitted); routing inside `plan_turn` (the eval would read it).

**Residuals:**
- A list or key change reaches an instance when it starts (Secret Manager values are resolved then): a redeploy.
- The warm-up is skipped by test clients that do not run the lifespan; such a process imports the SDK on the first
  Claude turn, on the event loop.
- Routing reads the route's setting rules from `core.claude_models`; a new refusal added to `claude_chat.open` without
  the grid test would let routing pick Claude and the turn fail with the generic sentence (S2 then falls back).
- Nothing is enabled: no secret, Variable or deploy setting exists (S3 wires the deploy; S6 is the owner's).
- Claude's web searches are counted by neither the grounded budgets nor the global governor (they count Gemini's
  grounded model names); production's cost alerts are priced for Gemini.
- If a client-build check failed, an error reporter that dumps frame locals would find the key in `turn_clients`'s
  frame (the standard logger prints no locals; operator rule, ADR-139).
- Enabling the list loads the Anthropic SDK and ADK's Anthropic module on every instance at start-up: watch instance
  memory (production has had out-of-memory kills).

### ADR-145: On the web's Claude route a failure before any tool falls back to Gemini and says so; any other failure stops with its kind; 30 model calls and 240 seconds a turn (GH #190 slice 7, S2, 2026-12-31)

**Superseded in part by ADR-148 (31 Dec 2026):** the fallback, the `notice` event and `FALLBACK_KINDS` are gone; a
failure before any tool stops and offers the standard model. The typed kinds, `unavailable`, the ceilings and the
eval's backend below stand.

Numbering: ADR-143 was merged as PR #446, ADR-144 as PR #448.

**Context:**
- Slice 2 of `docs/superpowers/plans/2026-12-31-claude-web-chat.md`. Slice 1 routes an allow-listed account's web turn to
  Claude and ends any Claude failure with today's one error sentence.
- The owner's decision 1 of 2026-12-16 (the design): *"A key rejected on this very turn: (a). Answer on the standard
  model with a notice, only within the reader's free turns for the day."* Section 5: *"b when the key itself fails as
  the turn starts; stop and say so when a turn fails part-way. The line is 'has any tool run'."* Appendix J: *"When the
  kind is a key failure, `tools_ran` is false and the plan allows a fallback, `run_turn` [...] sends a notice event,
  opens the Gemini backend with the same request and carries on. [...] In every other case the turn ends with an error
  event that carries the kind. The eval's route allows no fallback."* Appendix C adds a rate limit at turn start to what
  falls back, and has a busy or failing provider stop with a message.

**Decision:**
- **Fallback in `chat.turn.run_turn`.** When `open` or `asend` raises `ChatBackendError` with `tools_ran` false, a kind in
  `FALLBACK_KINDS` (`key_invalid`, `key_no_permission`, `no_credit`, `spend_limit`, `rate_limited` after the client's one
  retry, `unavailable`) and the plan carries a fallback route (only `chat.routing.web_route`'s Claude choice does), the
  turn sends `("notice", "standard_model")`, switches the turn's search state to the fallback's provider, opens the
  fallback with the same request and carries on; `TurnResult.fallback_reason` keeps the kind (slice 4 stores it). A
  repeated agent event is dropped (`_OnceLibrarian`, only on a turn that may fall back). Any other failure is raised as
  before. The daily limit is met: the endpoint applied it to this turn before the stream, and the turn stores one reader
  message.
- **`unavailable`**, a new kind: the route could not start and sent nothing. `ClaudeWebChatBackend.open` turns a refusal
  of its settings, key or models into it; `asend` turns a `ValueError` before the turn's first request (a client that
  refuses to build, the runner's own guards) into it.
- **`ClaudeWebChatBackend`**, the class the registry names `claude`: the eval's `ClaudeChatBackend` with `WebLimits`
  (240 s for the whole turn, `asyncio.timeout`, checked with `expired()` so no other `TimeoutError` is taken for it; and
  `RunConfig(max_llm_calls=30)` per ADK invocation, through an optional `run_config` on `LibrarianConversation` that the
  Gemini path never passes). Each ends as `call_ceiling`, never a fallback. A refusal by the Librarian's model
  (Claude's `refusal` stop, `FinishReason.SAFETY` in ADK 2.17.1, seen by a per-turn plugin through `metered_runner`'s new
  `extra_plugins`) that leaves `(no response)` ends as `refused`. The eval's backend keeps none of these.
- **The stream.** A `notice` event, `{"answered_by": "standard_model"}`, before the fallback's reply; nothing else in it.
  The `error` event carries `kind` only on a turn whose route was not Gemini's and only for a `ChatBackendError`; its
  sentence is unchanged; a Gemini turn's event is byte for byte today's. The web client today reads only the event types
  it knows (`frontend/src/api/client.ts`, the `event ===` chain) and the `detail` of an error, so an allow-listed turn
  before slice 5 shows today's page: the notice is skipped, the kind unread.
- **The conformance suite on Claude** (`conformance_claude.py`): the web route's backend on a fake API, every item run.
  Item 11 (no secret in a provider failure: it searches the raised error and the usage rows) and item 12 (spans to
  eval records, `test/data/evals/claude_trace_probe.py` in a process of its own: it searches the eval record, the
  metered rows and the files under its scratch folder) are written and pass; neither searches log records, which
  `test_the_key_and_the_readers_words_are_in_no_log_error_span_row_or_frame_of_a_failing_turn` does. Gemini keeps its
  skips. Item 9 reads the typed `call_ceiling` on Claude and ADK's own error on Gemini.
- **Found by item 1 and mended:** the Claude Explorer function tool declared its own docstring to the Librarian where
  Gemini's Librarian is given the registry's description (rule 2: one source). It now takes the registry's
  (`claude_explorer.registry_description`), pinned where a reader looks too
  (`test_claude_chat.py::test_the_claude_librarian_is_told_the_explorer_in_the_registrys_words`). What the Claude
  Librarian is told about the Explorer changes for the eval's Claude route too: the two smoke runs of 31 Dec and the
  timing trial ran on the old wording of that one tool description; no comparison has run; results from before this
  change are not directly comparable for the Explorer's use.

**Pinned by** `test/unit/test_api_chat_claude_fallback.py`: every kind after a tool stops with its kind, Gemini never
opened, the tool not run again, nothing stored; each fallback kind before any tool falls back with one notice before
the reply, Gemini's reply and rows, one stored reader message; `provider_busy` and `provider_error` at the start stop;
`unavailable` from a client that refuses to build and from `open`; the eval's plan never falls back; the 31st model
call and the turn's deadline (after a tool and before any) end as `call_ceiling` with every client closed and no
fallback; a refusal ends as `refused`; the reader leaving opens no fallback, stores nothing, closes the clients; the key
(frame locals included) and a phrase of the reader's (printed errors, logs, spans, rows, frames) in nothing on every
failing path; a Gemini turn's error event byte for byte, with or without a list; and the conformance suite on both
backends.

**Rejected:** falling back on `provider_busy` or `provider_error` at the start (appendix C says stop); a notice that
names the kind (the reader is told only that the standard model answered; the kind is the plan's and slice 4's);
the ceilings on Gemini (the design: a separate decision); wrapping the eval's backend.

**After the security review of #455 (31 Dec):** pinned besides: a fallback turn with `CHAT_IDEAS` and
`CHAT_CYCLE_CRITIC` on asks every helper of `find_books` through Gemini's provider with Gemini's models (the search
state's switch); the eval's `ClaudeChatBackend` has no limits, sends no `run_config`, has no deadline and keeps its
`ValueError`; the eval's own opener never falls back; a Gemini-route turn whose backend raised a `ChatBackendError` (a
fake) keeps today's frame, so the rule is the route's and not an accident of what Gemini raises.

**Residuals:**
- On the 240 s deadline or a cancellation the turn's tool threads (`find_books`, the Explorer) run on to their own
  deadlines and may write pitch rows with this turn's id after the reader got the error, with no reply stored
  (cancellation does the same on Gemini today).
- The 30-call ceiling caps the Librarian's own run only; a specialist's run is bounded by the 240 s alone.
- A key kind inside an ExceptionGroup (parallel tool work) reaches the stream untyped; a tool has run by then, so there
  is no fallback either way.
- When the Gemini fallback itself fails the frame has no kind, and the only trace of the Claude failure is the warning
  line naming its kind.
- The 240 s limit against Cloud Run's 300 s is not verified on Cloud Run.
- "Tools ran" is "the Librarian called a tool" (slice 3's residual): a tool that failed before writing still counts, so
  such a turn stops rather than falls back. With `CHAT_IDEAS` on, `find_books` is the Librarian's tool and counts the
  same way.
- A turn cut by the deadline while a helper request is out leaves that request running on Linux until its own timeout
  (ADR-139), billed with no usage row.
- A frame's locals hold the message being sent (`asend`'s argument), on Gemini too; no reporter in production renders
  them.
- Until slice 5 the reader is not shown the notice: the list stays empty until then.

### ADR-146: A stored reply says who answered it, in four nullable columns, only when it was not a plain Gemini turn; one shape, `answered_by`, stored, streamed and returned (GH #190 slice 7, S4, 2026-12-31)

**Amended by ADR-148 (31 Dec 2026):** the Gemini-answered rows are now only turns the reader chose the standard model
for (`fallback_reason` = the stopped turn's kind, or `unknown`); no fallback or "not set up" row is written any more.

Numbering: ADR-144 and ADR-145 were merged as PRs #448 and #455.

**Context:**
- Slice 4 of `docs/superpowers/plans/2026-12-31-claude-web-chat.md`; appendix J of the design lists the message columns
  (`provider`, `model`, `key_source`, `fallback_reason`). The label under a reply (slice 5) needs to survive a reload.

**Decision:**
- **Migration `e8f9a0b1c2d3`** (parent `d7e8f9a0b1c2`): four nullable `VARCHAR` columns on `messages`, no default, no
  index, no backfill, no constraint; `lock_timeout` 5 s. On Postgres 16 (production, key_facts) ADD COLUMN of a nullable
  column without a default is a catalog change: no rewrite, no scan. While it waits for its lock (at most 5 s), chat
  statements on `messages` queue behind it; a lock timeout rolls all four ADD COLUMNs back together, and the upgrade
  can simply be run again. Rollout: back up, migrate, read back, health of the previous image, merge, deploy
  (`docs/runbooks/messages-answered-by-migration.md`, with a pre-check script that refuses on any other state).
- **The model** maps them as `Usage`'s counts (d7e8f9a0b1c2): `deferred`, `server_default=FetchedValue()`, the mapper's
  `eager_defaults` off. An entity load names none of them; an INSERT that does not set them names none of them.
- **Written only for a turn that was not a plain Gemini turn** (`chat.turn.answered_by`), on the assistant message:
  a turn on the web's Claude route (`anthropic`, the route's Librarian model, the route's key source, no reason); an
  eval turn on the Claude route (`anthropic`, the Librarian model the eval's backend chose by the same rule,
  `core.claude_models.resolve` over the environment: never an empty name; `routing.librarian_model_of`); a
  fallback (the fallback route's provider, Gemini's Librarian model from `services.model_for`, its key source, the
  kind); an allow-listed account answered on Gemini because Claude was not set up (`gemini`, Gemini's Librarian model,
  `app`, the routing reason `no_key`, `settings` or `warm_failed`). A plain Gemini turn calls `append_message` exactly
  as before (no new argument), so its row and INSERT are today's. A turn that stops stores no reply, so no values.
- **The one shape, `answered_by`** (`transcript.AnsweredBy.as_dict`):
  `{"provider": "anthropic" | "gemini", "model": "<the Librarian's model id>", "key_source": "app" | "reader",
  "fallback_reason": null | "<kind or routing reason>"}`. It is the stored columns, the `answered_by` SSE event (sent
  after `text`, only for such a turn), and the key on an assistant message a conversation returns (only when stored).
  The preset is not stored: the Librarian's model names it for slice 5's label (Haiku 5.5 for Economy, Sonnet 5.5 for
  Balanced, Opus 5.5 for Best). It holds no key, no account id and no reader text.
- **Absent, not null**, on a plain turn's message and stream: the web client's `ChatMessage` type
  (`frontend/src/api/client.ts`) and its SSE handler ignore keys and event types they do not know, but an absent key
  leaves every other reader's responses byte for byte today's, which a null would not.
- **The read** (`transcript._answered_by`) is column-explicit, scoped to the reader, in a session of its own, quiet on any
  failure (the warning names the error's class), and runs only while `routing.claude_in_use()`: with the allow-list
  empty a conversation loads with exactly the statements it always did (`test_chat_rows_series.py` counts them).

**If the code ever meets the schema before the migration** (the start-up guard skipped: an unreachable database at a
cold start, or `MIGRATION_GUARD=off`) while the list is in use: the labelled INSERT runs in a savepoint and, when it
fails with SQLSTATE 42703 (UndefinedColumn, read from `pgcode`, nothing else), the reply is stored by exactly the plain
INSERT a Gemini turn makes, with one warning naming no reader text and no id; any other error is raised as before. The
paid reply is not lost and the daily count stays one per turn; labels written in that window are simply absent.

**Rule 11 invariant (stated in the migration and the model):** code on the schema before `e8f9a0b1c2d3` never names the
four columns unless it is storing who answered, which only a non-plain turn does, and that turn runs only on the new
image, which the startup guard holds back until the migration has run. Pinned on a real database (CI only):
`test/integration/test_messages_answered_by_db.py` drops the columns and runs a plain turn's writes, the transcript's
active conversation and history, the messages a conversation returns, the thread note and its items, the server's
history select and the daily-limit count; and after the migration, the previous image's INSERT, a plain reply's NULLs
and a Claude and a fallback reply read back. The eval: its run database is migrated to head before a turn; `preflight`
and the hold-out copy read no `messages` (`evals/holdout.py` skips the table); the eval's turns write through
`append_message` like the web's.

**Rejected:** a null `answered_by` on every message (changes every reader's responses); reading the columns in the
history query (names them before the migration); storing the preset name (the model says it, and a second word could
disagree); a read of who answered on every load with the list empty (one more statement for every reader).

**Residuals:**
- Once the allow-list is emptied again, stored labels are not shown (the read is gated); they come back with the list.
- `model` for a Gemini answer is the Librarian's configured model (`services.model_for`), not the response's own
  model version; for Claude it is the route's.
- The `db_integration` test has never run on the build host; CI is its first run.

### ADR-147: One web time limit of 15 seconds for every provider; a search may take 37 seconds and a turn's searches 49, so the shares add up again; a short search holds the web to its old 8 unless 7 stay for the look-up (GH #190, 2026-12-31)

**Context:**
- `cycle.Limits.web` was 8 s, set on Gemini (the chat's Explorer takes 1.9 s). In the new-cycle smoke run on the Claude
  route 5 of 6 web requests were late at 8 s.
- A timing trial on 31 Dec 2026 (#190) sent six requests exactly as the cycle sends them, with a 30 s limit: all six
  answered with three books each, in 5.3, 7.4, 7.9, 8.7, 9.6 and 12.0 s.
- The first version of this decision raised the web to 15 s and left the whole at 30. Its review showed what that costs:
  names-and-profile 3 s, Analyst 7 s and a web answer at 14 s left the look-up 6 s against a new book's 5.0 to 7.2, so
  the reply could run to 30 s where it had ended at about 18 s, without a web book either way; in a second search with
  14.5 s left, a web answer at 12 s left 2.5 s to look up.

**Decision** (three parts; the first is the owner's direction of 31 Dec 2026, the second answers his question of the
same day, "what about lifting the total time limit to accommodate the lifted search budget?", and the third is an
addition made after the review, beyond his questions, which he can reverse):
1. **One web share for every provider: `Limits.web` = 15.** No table by provider. An answer that is ready sooner is used
   at once, so the higher cap costs a quicker provider nothing in the ordinary case.
2. **The whole 30 → 37 and the turn 42 → 49,** so that the shares of the parts that follow each other add up to the
   whole again: prepare 3 + analyst 7 + web 15 + look_up 12 = 37. In a first search a web answer that uses its whole
   share takes nothing from the look-up. `turn - whole` stays 12: a second search after a first that used all of its
   37 has 12 s, as before. Worst cases: a search 37 s, 44 with the Critic's 7 on top; a reply's two searches 49, 63
   with two Critic steps (were 30, 37, 42, 56). Every part is used as soon as it is ready, so an ordinary reply is as
   quick as before.
3. **A search that starts with less than the whole holds the web to its old 8 s unless the look-up keeps 7 s:**
   `cycle.web_seconds(left, LIMITS)` = `min(left, 15, max(8, min(15, left - 7)))`, with `left` what is left of the
   whole when the web is asked (`Limits.web_at_least` 8, `Limits.look_up_kept` 7). The web never has less than before
   (8 s, or what is left), and more than 8 only while 7 s stay after it; never a negative time. In a first search `left` is at least
   37 - 3 - 7 = 27, so the rule never acts there; it acts in the second search of a reply. With 20 left the web gets
   13; with 15 or less, 8 or what is left, as before. **`look_up_kept` is 7 s:** a new book took 5.0 s to look up in
   the first look of #347, 7.2 at most; in the second look 4.6 (median) and 6.9 at most, with the sources still asked
   one after another (ADR-124's note of 2026-12-29 above). The tail after the sources answered, the write and the check,
   is 1 to 1.5 s (`finds.SECOND_FIND_GRACE`); whether those figures include it is not recorded. 7 s hold one look-up at
   its usual time and nearly the slowest seen; not a second after a first that fell.
- `catalog` (8, beside the web, needed only at the end and by a second find's question, which reads an answer that
  came in time whatever the clock says) and `scouts` (4, counted from the same moment as the web) do not move.
- The backstop wait for a stuck web thread stays `web + look_up` (27) within the whole: it bounds a thread that keeps
  both of its own limits (a web answer at 14 s and a look-up of 7 end at 21, past a 20 s wait; a test holds this). The
  search without ideas, which asks no web, waits for its plain catalog search as before, `web_at_least + look_up` (20).

**Rejected:**
- A share by provider (8 on Gemini, 15 on Claude): two numbers to keep in step with two providers' speeds, for no gain
  in the ordinary case, where an answer is used as soon as it comes.
- 15 s with the whole left at 30 (this PR's first version): see the review's timelines above.
- A whole of 40: three seconds that no part of a first search can use. Each part already waits for its own result only,
  and the work between the parts (choosing, the answer) had no share before either; nothing found needs slack.

**Consequences:**
- **Gemini, ordinary case:** nothing changes. **A web request that does not answer at all** in a first search holds its
  idea up to 15 s, 7 more than before, with nothing gained. **The worst case** of a search is 7 s longer (37 against
  30), **but for the same inputs a reply can end up to 19 s later than before:** names and profile 3 s, Analyst 7 s, a
  web answer at 14.9 s and a look-up that runs its full 12 s end at 37 s, where the web was cut at 8 and the search ended
  at about 18 s. The reader usually gets a web book for those 19 s, and nothing if the sources hang. That is the price
  of the higher limits. In a short second search the rule brings the web back to 8.
- **Where it runs:** on Gemini for every reader; on Claude in the web chat for accounts on its allow-list (empty by
  default, ADR-144) and in the eval. The 15 s share, the wider retry window and Claude's continuation chain below are on
  the live path as soon as anyone is allow-listed.
- **A second paid try in a wider window.** Both helpers send one more request after an error that may pass (a 429, a
  5xx, a broken connection or a timeout) only with at least 3.5 s of the request's time left (`gemini_helper._send`,
  `claude_helper._send`; `_WORTH_TRYING_SECONDS` 3 plus a pause of 0.5): within 11.5 s of a first try given 15, within
  4.5 of one given 8. A hung request still gets no second try: Gemini's read limit (15 s for a 15 s request, was 10)
  and Claude's limit (the time left) end the first one after the window. A second try that starts late in the window
  has 3.5 to 4 s, less than the quickest Claude answer of the trial (5.3 s): it would most likely be billed and thrown
  away.
- **How many requests one web call can send.** On Gemini at most two, as before. On Claude a paused
  search (`pause_turn`) is sent back at most twice (`ClaudeHelper.max_continuations`), only with 3 s left, and each of
  those sends may itself be tried once more: up to 3 billed responses and, in theory, 6 HTTP requests in one call, as
  before; the window for a continuation is now a pause within 12 s of a 15 s request (was within 5 of 8), which makes
  the longer chains more reachable.
- **A web answer that comes after its time is thrown away and billed,** as before at 8; such answers are now rarer.
- The eval's per-turn timeout (300 s) and Cloud Run's request limit (300 s, the default; `deploy.yml` sets none) are far
  above a reply's 63 s of searches. `evals/helper_calls.WAIT_SECONDS` (20 s from the end of a case) covers a Gemini
  second try left behind, which ends at most 12 s after the case.
- No session is held across a wait that grew: the catalog's search has its own short session, the look-ups take theirs
  only while writing (`finds.LANE_SESSIONS`), and nothing waits for a source with a session open.

**Residuals:**
- 15 s leaves 3 over the slowest of the six Claude answers; six requests are a small sample. A slower day would show as
  `web_N` in the record's `late` again.
- In a short second search 7 s for the look-up is below the slowest look-up seen (7.2 s).
- **"Never less than before" holds for the web's time, not for the look-up's.** In a short second search with W s left
  when the web is asked, 15 < W, the look-up keeps `look_up_kept` (7) after a web answer that used its full allowance
  (W - 7; W - 15, which is more, once W is 22 or more), where before it kept min(12, W - 8) after one that used its 8. It only bites when the web answers
  later than 8 s, which is exactly when the old limit had no web answer to look up at all: with the finding scouts off
  the reader is never worse off in books (an answer within 8 s has the same look-up as before, a later one has at least
  7 s where before it had none), only slower when the web hangs. With the finding scouts on, their finds are looked up
  after the web is settled, so a web that answers late or hangs leaves their look-up 7 s or so where before it had
  min(12, W - 8): there the reader can be worse off.
- Not measured: how often a Gemini request answers between 8 and 15 s, and how often a search now runs past 30 s.

### ADR-148: In the web chat a failure before any tool stops the turn and asks; no model but the route's answers unless the reader presses "Answer with the standard model" (GH #190, 2026-12-31)

Numbering: ADR-147 was merged first, as PR #459.

**Context:**
- Claude in the web chat merged switched off in five slices (PRs #448, #455, #456, #457, #458): an allow-listed
  account's turn that failed at Claude before any tool was answered on Gemini inside the same request, with a
  `notice` event and a label under the reply (ADR-145, ADR-146); an allow-listed account whose route was not set up
  was answered on Gemini with a warning in the logs (ADR-144).
- The owner, 31 Dec: *"it's sort of a quiet fail until the response is received and the provider shows. [...] if the
  first Librarian turn is refused, we need to come back to the user and let them know rather than silently
  redirecting them."* His decision, verbatim: *"190 web: a failed first call stops and asks including your advice to
  stop mid-turn."* This replaces decision 1 (a) of the design of 16 Dec for the web chat.

**Decision:**
- **No second model inside one request.** `chat.turn.run_turn` no longer falls back: a failure is raised as it came.
  Removed: `TurnPlan.fallback`, `RouteChoice.fallback`, `FALLBACK_KINDS`, `_OnceLibrarian`, `_may_fall_back`, the
  `NOTICE` event and its SSE frame, the search state's switch of provider, `TurnResult.fallback_reason`, and the
  activity trail's notice line in the frontend.
- **The offer.** On a turn of an allow-listed account (`turn.typed_failures`: a route other than Gemini's, or a route
  that was not available), the `error` event carries `kind` as before and, for a `ChatBackendError` with `tools_ran`
  false and a kind in `turn.OFFER_KINDS`, `"offer": "standard_model"`. Nothing is stored for the stopped turn (no
  reader message, no reply), as on any failed turn.
- **Routing that cannot use Claude stops too.** For a listed account with no key, a refused preset or setting, a failed
  warm-up, or a routing fault after the account was found on the list (`routing_failed`, new), `web_route` returns
  `unavailable` and `run_turn` raises `ChatBackendError("unavailable")` before anything is opened; the stream offers
  the standard model. A fault before the list is read, or for an account not on it, is still Gemini: a routing fault
  never costs an ordinary reader the turn.
- **"Answer with the standard model"** is a new request: the same message with `standard_model: true` and
  `standard_model_reason: <kind>`. The endpoint routes as always (`routing.web_route(user.id)`, still its one routing
  call, pinned by `test_claude_chat.py`) and then applies `routing.chosen_standard`: `STANDARD_CHOICE` (Gemini's route)
  for a listed account, whatever its own route was; the choice unchanged for any other account. Routing has by then
  read the key's presence and the preset as on any listed turn, and may write its plain-text "stopped" warning for an
  unavailable route although the chosen turn goes on; the `chat_route` line says `chosen_standard`. A non-boolean body
  value is a 422 before anything is planned. `chat/turn.py` names no provider (pinned): it speaks of the route and the
  allow-listed route. The field can only move a
  turn to Gemini: no field selects Claude, a preset or a key, and unknown body fields are not read. The reply is
  stored with ADR-146's four columns: `gemini`, Gemini's Librarian model, `app`, and `fallback_reason` = the kind when
  it is in `OFFER_KINDS`, else the fixed word `unknown` (`turn.chosen_reason`): never the client's text.
- **The daily limit** counts stored reader messages (`budgets.chat_turns_today`), and a failed turn stores none, on
  Gemini as on Claude (unchanged). Before: a key failure before any tool cost one turn (the Gemini answer); a busy or
  failing provider cost none and the resend one. Now: a stopped turn costs none; "Try again" or "Answer with the
  standard model" costs one, if it answers. Each request still passes the limit check before its stream.
- **The 300 s question of ADR-145's review is gone:** one request now runs at most one route's turn, so a late Claude
  failure can no longer be followed by a whole Gemini turn in the same request. Checked: `run_turn` opens one backend;
  the endpoint plans one turn; the chosen standard turn is a request of its own.
- **One log line,** `chat_route` (`core/search_log.py`, stdout JSON, INFO when answered, WARNING otherwise), for every
  turn of an allow-listed account, written by `chat.stream.sse_turn` when the turn ends: `provider` (`anthropic`,
  `gemini`, or `none` when stopped at routing), `why` (`allow_listed`, `chosen_standard`, `unavailable:<reason>`),
  `outcome` (`answered`, `stopped`, `left`), and for a stopped turn `kind` (`untyped` for an error without one) and
  `offered`. Nothing about the account, the reader or the message. An ordinary turn writes nothing new. The switch-on
  runbook's check reads it (`jsonPayload.message="chat_route"`); its plain-text warnings stay.
- **The eval** is untouched: its plan never carries `unavailable` or `chosen_standard`, `run_turn` raises, and the
  offer is the web stream's alone.

**The kinds** (Claude route of an allow-listed account; "offer" = the two buttons):

| Kind | Before any tool | After a tool |
|---|---|---|
| `key_invalid`, `key_no_permission`, `no_credit`, `spend_limit` | stops, offer | stops, no offer |
| `rate_limited` (after the client's one retry) | stops, offer | stops, no offer |
| `provider_busy`, `provider_error` | stops, offer (newly offered: nothing was written, Gemini shares neither key nor provider) | stops, no offer |
| `unavailable` (the route could not start, or routing could not use it) | stops, offer of the standard model only: no "Try again", which cannot help until a redeploy (the client's table, `chatOfferRetries`) | not reachable |
| `call_ceiling` (the 240 s deadline; the 30-call ceiling needs tools) | stops, offer (Claude did not answer in time; nothing written) | stops, no offer |
| `refused` (Claude's own refusal) | stops, no offer (offering another model would route around the refusal) | stops, no offer |
| an error without a kind on the Claude route | today's sentence, no offer | same |
| any failure of a chosen standard turn (Gemini's route) | today's frame byte for byte, no offer | same |

**Pinned by** `test/unit/test_api_chat_claude_fallback.py` (through the endpoint: frames, the backends opened, what
is stored, usage rows, the `chat_route` line): each kind before and after a tool; `unavailable` from the client and
from `open`; the chosen standard turn for every offered kind (Gemini opened alone, Claude never asked, one reader
message and one reply, `answered_by` with the kind); junk reasons stored as `unknown`; extra fields and a non-boolean
`standard_model`; the field from accounts not on a valid list byte for byte (frames, routes, stored rows with
`answered_by` absent, usage rows, logs, stdout); routing unavailable for each reason and the chosen turn after it; a
routing fault for an ordinary account; the eval's opener; the ceilings; the reader leaving; the key and the reader's
words in no log, stdout line, error, span, row or frame on seven failing paths. `test_chat_routing.py`: the standard
choice reads only the list; only `True` counts; a fault after the list check is `routing_failed`. Frontend
(`ChatView.test.tsx`, `ChatView.answeredBy.test.tsx`, `client.test.ts`): the block, its two buttons, the request body,
the double-press guard (mutation-checked), focus, a second failure, a new message instead, New chat.

**Rejected:** the silent fallback with a notice (the owner's "quiet fail"); carrying a half-done turn over to the other
model after a tool ran (the owner agreed to keep the stop; to be reconsidered only if such failures prove common);
offering the standard model after Claude's own refusal; a "Try again" button after a tool ran (unchanged by decision);
naming the button's reason with free text from the client.

**Residuals:**
- A stopped turn may leave an empty conversation row when it was the first message of a new conversation (as any
  failed turn does today); the retry continues that conversation.
- On a stop after Claude's deadline or a cancellation, ADR-145's residual stands: tool threads may run on and write
  pitch rows with the stopped turn's id; before any tool there are none.
- An `unavailable` stop is persistent until a redeploy, whether routing found the route unusable (`no_key`,
  `settings`, `warm_failed`, `routing_failed`) or the backend refused at open time (a setting `open` refuses, a client
  that will not build): so the client shows only "Answer with the standard model" for it, with the line "Claude is not
  set up right now. Shelfwright's standard model can answer instead."; the server still sends the offer, and which
  buttons show is the client's per-kind table beside the sentences.
- A junk type in the new fields (`standard_model: null`, `"claude"`, `[true]`; `standard_model_reason` as a list or a
  number) is a 422 for any account, where main answered 200 because it ignored unknown fields; no real reader sends
  them (the frontend sends the fields only after an offer; cached older frontends send nothing), and the 422 comes
  before the daily-limit check.
- An allow-listed account can retry a stopped turn without the daily limit counting it, and a stop at the deadline of
  the first call is billed each time (main had the same exposure for the kinds it did not fall back on).
- A stop followed by the reader typing something new leaves the stopped message on the screen but not in the stored
  history, so the model does not have it, and a reload drops it.
- The sentences say "the Claude key", which is the app's today and may be the reader's with #192; the error event does
  not say whose key failed, so a "your key" wording would need the key source on the event.
- The column keeps its name `fallback_reason` (no migration); it now means "the kind the reader chose the standard model
  after". Rows written under ADR-145/146 with routing words (`no_key`, `settings`, `warm_failed`) cannot exist in
  production (the list was empty), and the label reads any reason the same way.
- The `chat_route` line is written when the stream ends; a process killed mid-turn writes none. A turn that finished
  while the stream was paused at a frame, before the reader went away, is logged as it ended (`answered` or
  `stopped`), not as `left`.

### ADR-149: A reader's own key is sealed with Cloud KMS, bound to its reader and vendor, under one KMS key fixed for the process; the plaintext is a type that does not print; nothing uses the store yet (GH #192 slice 1, 2026-12-31)

**Context:**
- Stage 5 of `docs/superpowers/specs/2026-12-16-own-claude-key-design.md`, planned in
  `docs/superpowers/plans/2026-12-31-own-claude-key.md` (six slices; the owner's decisions of 31 Dec at its top: add
  `google-cloud-kms`; a marked key and the daily cap stop and ask; no pilot; presets as the mock-up, Balanced default;
  limits as the design).
- The parked key store (`feat/byok`, PR #157, never merged) had the shape but not the safety the design asks for:
  no binding of a ciphertext to its row (a row copied onto another reader decrypted as theirs); `KMS_KEY_NAME` re-read
  on every call "so an operator can point at a new key without a redeploy", and decrypt ignored the row's stored key
  name; `decrypt_key` returned a bare `str`; errors chained the KMS error (`from e`). Its fake KMS reversed the bytes
  and ignored any binding, so its tests could not have caught a missing one.

**Decision:**
- **`core/claude_keys.py`**, lifted from `byok/core/byok.py`: `KeyStore(kms_key_name, client_factory=)` with `seal`
  and `open`; `default_store()` reads `KMS_KEY_NAME` once, on first use, and keeps the store for the life of the
  process (`set_default_store` is the test seam). A name that is not a crypto key's resource name (a version, a
  blank, anything else) is `not_configured`.
- **Bound to the row:** KMS additional authenticated data `shelfwright/user_credentials/v1/<user_id>/<vendor>` on
  both calls; the vendor must be a short lower-case word and the reader a UUID, so no two rows share a binding.
- **One key:** `open` refuses a row whose `kms_key_name` is not the store's before asking KMS (`key_name_mismatch`).
  Rotation by key version is safe; pointing the service at another key name is not.
- **Integrity:** CRC32C of plaintext, data and ciphertext sent and checked as Google's samples do; a response that fails
  a check, or names a key version of another key, is `integrity`. `google-crc32c` (already locked through
  `google-genai`) is declared because our code imports it.
- **The plaintext:** `ReaderKey`, a slotted type that prints `ReaderKey(***)` however it is formatted, refuses pickling,
  copying, JSON and change, has no `__dict__`, and gives its value only to `reveal()` (and its last four to `hint`).
- **Errors:** `KeyStoreError(reason)` with a fixed message, raised outside any handler (no cause, no context), from a
  frame whose locals hold the key only as a `ReaderKey`: the KMS request and response, which hold the plaintext, are
  locals of helpers that have returned by then (and are cleared in a `finally`, so a cancellation leaving through a
  helper finds them empty), and a KMS error becomes a reason there and is dropped. A response that cannot be checked
  (an unset checksum, a plaintext that is not UTF-8) is `integrity`, not `kms_failed`. Logs name the reason and the
  error's class, never its message.
- **The KMS client's own logging (after the security review of #463).** google-cloud-kms's generated gRPC transport
  attaches a `_LoggingClientInterceptor` to every channel; per call, when its module logger
  `google.cloud.kms_v1.services.key_management_service.transports.grpc` is enabled for DEBUG, it serialises the whole
  request and response into a debug record (an encrypt's plaintext, a decrypt's plaintext).
  `google.api_core.client_logging.initialize_logging`, run when a client is built, gives the loggers named by
  `GOOGLE_SDK_PYTHON_LOGGING_SCOPE` DEBUG and a stdout handler, but skips a logger that already has a level, a handler
  or propagation off (read in the published source, 31 Dec 2026). So the store (a) pins the KMS client's module loggers
  (`KMS_LOGGERS`: the gRPC, async gRPC and REST transports and the client) to WARNING with propagation off before the
  client is built, and (b) before every call refuses with `logging_unsafe`, making no call, while
  `GOOGLE_SDK_PYTHON_LOGGING_SCOPE` is set at all or any of those loggers is enabled for DEBUG (the interceptor's own
  test). The same refusal while `GRPC_TRACE` is set (second review pass): gRPC's trace flags `secure_endpoint`
  ("Bytes flowing through encrypted channels"), `tcp` and `event_engine_endpoint_data` write a channel's bytes to stderr
  before TLS (grpc/grpc `doc/trace_flags.md`). Operator rule: **never set `GOOGLE_SDK_PYTHON_LOGGING_SCOPE` or
  `GRPC_TRACE` on the service** (runbook, key_facts).
- **Who may use it:** only the Claude web backend (a reader's turn, slice 3) and the key endpoints (slice 2). IAM cannot
  draw this line (the enrichment handlers run in the same service as the same account), so a test parses every file of
  `src/agentic_librarian/`, `scripts/` and `alembic/` except the store's own file (left out by its full path, so another
  file named `claude_keys.py` is read) with Python's own parser and fails on any that names the module: an `import` or `from ... import` resolving to it (relative imports resolved against the file's package; any
  spacing, parentheses or semicolons), `*` from its package, any attribute access `.claude_keys`, or any string
  constant other than a docstring containing `claude_keys`. Today nothing does. What it cannot see: a name assembled
  from pieces at run time, or reached through `getattr` with such a name; tests are not scanned.
- **Dependency:** `google-cloud-kms>=3.19,<4`; `uv lock` (uv 0.13.13, CI's) added that one package and moved nothing.
  Imported only inside `_kms_client`, so importing the module loads no Google client (a fresh-process test measures
  that the API loads neither the store nor the client).
- **No automatic rotation of the KMS key** (decided with the review): `infra/14-kms.sh` sets no rotation period.
  What it seals are readers' own API keys, which each reader rotates at Anthropic and replaces in Settings; a KMS
  rotation would not re-seal stored rows, so it adds a schedule to watch without changing what an attacker with a
  stored ciphertext needs. A new version made by hand, or a period added later, stays readable (decrypt names the key,
  not a version).
- **Migration `f9a0b1c2d3e4`**: seven nullable columns beside the ciphertext (`key_hint`, `enabled`, `preset`,
  `daily_cap`, `status`, `status_reason`, `status_at`), a check of `daily_cap` (empty or 1 to 200), and nullable
  `usage.turn_id` for the daily cap's count. No DDL defaults: an empty setting reads as its default in code (off,
  Balanced, 30, working). Mapped deferred with FetchedValue and no eager defaults (rule 11). `infra/14-kms.sh` creates
  ring `librarian`, key `reader-keys` and one grant on that key alone; the owner runs it later (slice 6).

**Pinned by** `test/unit/test_claude_keys.py` (strict fake KMS `test/unit/fake_kms.py`: a row copied to another
reader, another vendor, or opened by a store on another key does not decrypt; a row naming another key is refused
without a KMS call; every failure path searched for a canary key in the error, its args, chain, traceback rendered with
locals, everything reachable from it, logs at DEBUG and stdout; the secret type printed every way; the source pin and its
positive controls (the five forms the review found a regular expression missed among them); the logging pin and guard;
an interrupt from inside the KMS call; the bounds of a key's length; the fresh-process test; one shape test against the
real package, CI only), and
`test_own_claude_key_store_migration.py` and `test/integration/test_own_claude_key_store_db.py` (CI only: up and down,
today's reads and writes on the schema before it, the previous image's INSERTs after it, the new columns read back,
the cap's check at 1 and 200 accepted and 0, 201 and -5 refused; the exact check text is pinned without a database), and `test_own_claude_key_migration_runbook.py` (the runbook's scripts parse and call no git; the pre-check's
blob id, computed in Python, is the pinned migration file's; the read-back's normalised check definition).

**Rejected:** KMS over REST with `google-auth` (our own HTTP code on every own-key turn) and an envelope with a master
key from Secret Manager (the key in every instance, no record per decrypt), both laid out for the owner in the plan's
section 7; `NOT NULL` columns with DDL defaults (an additive, catalog-only migration was preferred); re-reading
`KMS_KEY_NAME` per call (the parked design).

**Residuals:**
- Python cannot wipe a `str`: after `reveal()` the plaintext lives in memory until it is collected; only a memory dump of
  the instance could show it.
- A `BaseException` (a cancellation) raised during the KMS call itself is never caught here; it leaves through the
  helper's frame, whose plaintext and response locals the `finally` has cleared (pinned), but through Google's library
  frames too, which hold the request (and, on decrypt, the response) by nature. An error reporter that renders frame
  locals stays forbidden in production (ADR-139's operator rule).
- The logging guard is measured on a fake client: the real interceptor is not run in the tests (the CI-only shape test
  checks that the pinned logger names are the real modules' `_LOGGER`s and that the interceptor still exists). A future
  google-cloud-kms that logs through another logger name, or past the module logger, would pass the guard until that
  test is updated. Building a KMS client also sets the `google` logger's propagation off if it is unconfigured (the
  library's own set-up, which google-cloud-tasks already does in production).
- `GRPC_TRACE` is read by gRPC once per process, at the first `grpc_init` (in Python, the first channel, which may be
  another client's before any key call), and cached (`config_vars.cc`, `trace.cc`); the store reads the environment at
  each call, so a value present at start-up and removed from the environment since keeps tracing on unseen. The
  operator rule is the gate for that.
- Another thread could switch a KMS logger to DEBUG between the check and the call; named, negligible (only code in the
  same process can, and such code could read the key anyway).
- Anyone who can deploy can ship code that decrypts: the deployer account may act as `librarian-api-runtime`
  (`infra/05-iam-wif.sh`, `roles/iam.serviceAccountUser`), and the runtime account holds the KMS grant. Review of what
  merges to main is the gate, as for every other secret the service reads.
- KMS's refusal of a mismatched binding has been read in Google's documentation and seen only against the fake; it is
  first proven against real KMS in the owner's own-key step (slice 6).
- A caller that passes a plain `str` to `seal` is refused (`bad_input`), but its own frame still holds that string.
- The source pin cannot see a module name built from pieces at run time; review is the gate for that.
- Not run against real KMS: the request and response shapes are pinned to the locked package in CI; the first real call
  is the owner's own key in production (slice 6).

### ADR-150: A reader's own key is saved, changed, checked again and removed through five routes on the signed-in reader's own row; the check lists one model; dark unless CLAUDE_OWN_KEYS=enabled (GH #192 slice 2, 2026-12-31)

**Context:**
- Slice 2 of `docs/superpowers/plans/2026-12-31-own-claude-key.md` (sections 4.2, 4.3; the owner's decisions of 31 Dec:
  Economy and Balanced offered, Best later, default Balanced; cap 1 to 200, default 30; the feature off or on for every
  account). Builds on the key store of ADR-149; no migration (its columns exist since `f9a0b1c2d3e4`).

**Decision:**
- **`api/claude_key.py`**, `/api/me/claude-key`, always `user.id` from the session and vendor `anthropic`:
  `GET` (status; column-explicit, never `encrypted_key`), `PUT` (save or replace), `PATCH` (switch, preset, cap),
  `POST /check` (try again), `DELETE` (idempotent). Responses carry fixed words and the status shape only.
- **The gate:** `CLAUDE_OWN_KEYS` stripped equal to `enabled`, nothing else. Off: `GET` is `{"available": false}`, every
  other route 404 `not_available`, and nothing reads the table, the key store or Anthropic.
- **No echo of the key:** this router's route class answers its own request-validation errors (wrong type, missing or
  extra field, malformed JSON) with a fixed 422 body, so FastAPI's default handler, which quotes the input, never sees
  them. The field is `SecretStr`; the handler makes a `ReaderKey` at once. Malformed (empty, over 512 characters,
  anything but `A-Za-z0-9-_` after stripping) and Admin keys (`sk-ant-admin`) are refused before any request.
- **The check (`agents/claude_key_check.py`):** one `GET /v1/models?limit=1` on the helper's pinned sync client
  (`claude_helper.make_client`, 10 s, no SDK retry, no retry of ours), closed after it; the key only in the credential
  header. Outcomes from the shared `error_kind`: 401 `key_invalid` and 403 `key_no_permission` refuse the save; 402 /
  billing `no_credit` and the spend-limit 400 save the key marked not working with that reason; 429, 5xx, 529 and no
  answer are a 503 that changes nothing. Only an outcome word and a status leave the module.
- **Save:** one `INSERT ... ON CONFLICT (user_id, vendor) DO UPDATE` setting the key's columns only (ciphertext, KMS key
  name, hint, state, state time, saved date). A first save switches the key on with Balanced and 30; a replace keeps the
  reader's switch, preset and cap. A second first save racing the first updates instead of failing (this replaces the
  parked code's savepoint-and-retry).
- **Settings and marks** never move the saved date (`updated_at = updated_at`, against the column's `onupdate`); the
  switch is changed only by `PATCH`; a mark is set only for a finding about the key and cleared by a successful check.
  A mark names the ciphertext it checked in its WHERE (the automated reviews of `ba0151b3`): a key replaced or removed
  while try again waited on Anthropic is not matched, the route answers 409 `key_changed`, and the new key keeps its
  own state.
- **Rate limit:** 5 checks (save and try again together) per account per 10 minutes, in process; refusals before the
  check (malformed, Admin, no key) are not counted.
- **Order (after the security review):** a save asks for the key store and `logging_unsafe()` before it takes a slot,
  so a service that cannot store a key sends nothing to Anthropic and cannot serve as a validity oracle (503, no slot,
  no request). KMS being down is known only when the key is sealed, after the check; that stays. Try again opens the
  key first and takes its slot only after a successful open, right before the check; a reader whose slots are used
  up is refused 429 before the row is read or the key opened (`CheckLimit.full`). The pre-check asks
  `claude_keys.logging_unsafe_after_pin()`, one call that pins the KMS client's loggers once for the process and then
  asks: asking alone, before any client had pinned them, refused every call in a process whose root logger is at DEBUG
  (the delta review). Pinned once, so a logger set to DEBUG later still refuses; slice 3 uses the same call. The save answers from the row
  its `INSERT ... RETURNING` wrote, with no second read.
- **The route class** also answers a body it cannot parse (not UTF-8: FastAPI raises Starlette's `HTTPException` 400
  `from` the `UnicodeDecodeError`, whose `.object` is the whole body) with the same fixed body, built after the
  `except` block, so nothing holding the body reaches the app's handlers. Only that exact failure is replaced (status
  400, FastAPI's detail "There was an error parsing the body", pinned against the installed source, and a cause);
  every other `HTTPException` passes through with its own status: the routes' refusals, and the sign-in dependency's
  401 and 503, which are chained (`from e`) in `api/auth.py`. A failed request's error kind is never read as `ok`: only the failure words
  pass, anything else is `provider_error`.
- **Failures:** the key store's refusals (`not_configured`, `logging_unsafe`, KMS, integrity) and database errors are a
  503 "Shelfwright cannot store a key right now" and a warning naming the reason or the error's class.
- **Imports:** the key store and the check are imported inside the handlers, so importing the API loads neither nor the
  Anthropic SDK (slice 1's and stage 4's fresh-process tests still hold). The source pin's allow-list gains
  `agents/claude_key_check.py` (it takes a `ReaderKey`, never opens one).
- **The pool:** start-up hands the module the shared pool with `set_rows(PostgresRows(shared))`, deliberately not a
  `set_db_manager`, which the eval would swap onto its own database (`evals.suite.DB_MANAGER_MODULES`); the eval never
  touches reader keys.

**Pinned by** `test_api_claude_key.py` (every route, refusal and side effect on an in-memory table, the strict fake KMS
and a scripted wire under the real pinned client; the SQL compiled for Postgres), `test_claude_key_leaks.py` (a canary
through every path, malformed bodies included: response body and headers, logs at DEBUG, stdout and stderr, the row,
no usage row), `test_claude_key_check.py` (one request, the URL, each status, the environment cannot move it), and
`test/integration/test_claude_key_db.py` (CI only: the round trip on Postgres, the conflict path, the saved date held,
another reader and a gemini row untouched, no usage row).

**Rejected:** a per-router exception handler (FastAPI has none; the route class is the documented seam); reading the raw
body by hand (loses the model's typing); counting refused saves against the limit (a reader correcting a typo is not
abuse).

**Residuals:**
- The save and try-again routes tell a signed-in member whether a key is valid: 5 tries per 10 minutes per instance
  (10 with two instances; the count starts again on a restart or a new revision). A member can also save a key that is
  not theirs and, from slice 3, spend on it. This is inherent to bringing your own key; it is bounded by invite-only
  sign-up and the limit.
- A stored key that can never be opened (a binding mismatch, an integrity failure, another KMS key name) keeps its
  "working" mark; try again answers 503 each time until the reader replaces the key. Whether a turn marks such a key
  is open, for slice 3 to decide.
- Two try-again requests at once can both pass `full`, then one fails `take` after an extra read and decrypt: the work
  per reader is bounded by the limit plus one.
- FastAPI's opt-in telemetry (0.166: `TelemetryData.body`) would hold the request body, the key included. The app does
  not enable it, and must not on these routes.
- A key sent in a query string or a path by a broken client would be in the request log (Cloud Run logs URLs). The
  routes ignore query strings, and the frontend never sends one.
- What is not known about Anthropic: that `GET /v1/models` is free rests on its description as read-only metadata,
  not on a price list; whether it refuses an organization-scoped key is unknown, so slice 3's first turn must handle
  that.
- The SDK logs a failed request with its traceback at DEBUG; production does not run at DEBUG (ADR-139's operator rule).

### ADR-152: A reader's own Claude key is switched on by one repo Variable, for every account at once; unset, the deploy is today's (GH #192 slice 6, 2027-01-01)

**Context:**
- Slice 6 of `docs/superpowers/plans/2026-12-31-own-claude-key.md` (section 2 "S6", section 6). The owner's decision 3
  of 31 Dec 2026: no pilot. `CLAUDE_OWN_KEYS` has two states, off for every account and on for every account; nothing
  limits it to the allow-list. He uses his own key in production before readers are told, and accepted that between
  the switch and his announcement the only gate is that readers have not been told.
- Slices 1 to 5 (ADR-149, ADR-150, ADR-151 and the chat's words) are dark until the service has `CLAUDE_OWN_KEYS=enabled`
  and `KMS_KEY_NAME`. `--set-env-vars` replaces the whole set on every deploy, so a setting made by hand would be wiped
  by the next deploy: the switch must live in the workflow, as `CLAUDE_WEB_SECRETS` does (ADR-144).

**Decision:**
- **The gate** is one block at the end of `--set-env-vars` in `deploy.yml`:
  `${{ vars.CLAUDE_OWN_KEYS == 'enabled' && format(',CLAUDE_OWN_KEYS=enabled,KMS_KEY_NAME=projects/{0}/locations/us-central1/keyRings/librarian/cryptoKeys/reader-keys', vars.GCP_PROJECT_ID) || '' }}`.
  **Off** (unset, empty, or any value but `enabled`): it renders nothing, so the flags are today's byte for byte and
  neither setting exists on the service. **On**: exactly two plain settings are added; no secret, no other flag.
- **The service is told the literal `enabled`, never the Variable's value.** GitHub's `==` ignores case and does not
  strip; the app (`api.claude_key.own_keys_on`, `chat.routing.own_keys_on`) strips and compares exactly. Because only
  the literal reaches the service, the two always agree: `enabled`, `Enabled`, `ENABLED` turn it on (the same rule as
  `CLAUDE_WEB_SECRETS`); ` enabled `, `true`, `on` and everything else leave it off. GitHub expressions have no
  case-sensitive comparison, so refusing `Enabled` would need a script step that reads the Variable; not worth a new
  place that handles a `CLAUDE_` setting.
- **The key name** is built from `vars.GCP_PROJECT_ID` and the ring, key and region `infra/14-kms.sh` creates. It is a
  resource name, not a secret, and is printed in the public Actions log. A test derives the expected name from the
  script and `infra/00-config.sh` and compares; the name must never change once a key is stored (ADR-149).
- **Switching off** is deleting the Variable and deploying: `--set-env-vars` removes both settings. Stored rows stay
  sealed and open again when the switch comes back. The emergency stop is disabling the KMS key's version(s): every
  stored key becomes unreadable at once and a reader's turn stops and asks (ADR-148, ADR-151), never another model
  without the press.
- **Operator rule, pinned:** neither of the two logging variables of ADR-149's rule appears anywhere in `deploy.yml` or
  `Dockerfile.api` (not even in a comment, so a plain search finds none).
- The owner's steps: `docs/runbooks/own-claude-key-switch-on.md` (O3 to O7, proofs, manual checks, switching off,
  emergency stop, what stays unproven).

**Pinned by:** `test/unit/test_claude_web_deploy_wiring.py`: the workflow source is today's plus the three blocks; every
off value, in both states of `CLAUDE_WEB_SECRETS`, renders exactly the expected flags (built from today's text, not
from the workflow); `enabled` in any case adds exactly the two settings at the end of the list and changes no other flag
or secret; the app's gate, fed the rendered setting, is on exactly for the on values; the key name equals the one
`infra/14-kms.sh` prints and is accepted by `KeyStore`; no `--update-env-vars` or similar that would keep a setting
after switch-off; no other step names `KMS_KEY_NAME`; the two logging variables absent from `deploy.yml` and
`Dockerfile.api` and from the rendered settings; whole pairs in all four combinations; the runbook names the Variable,
settings, key and commands. **Mutations run** (each fails a test): the compare loosened to any non-empty value or to
`contains`; the service told the Variable's own value; the wrong Variable; the key or ring name changed in the workflow,
or the key name changed in `infra/14-kms.sh`; an `--update-env-vars` added; `--set-env-vars` turned into
`--update-env-vars`; a logging variable added to a step's environment.

**Rejected:** a pilot value limited to the allow-list (decision 3); a secret for the key name (it is not secret, and a
missing secret would fail the deploy); setting the two by hand with `gcloud run services update` (wiped by the next
deploy); a script step to make the compare case-sensitive (see above).

**Decided by the owner, 1 Jan 2027** (the three questions of the PR):
1. **Proof (a) is not run.** A manual proof against production with a temporary decrypt grant to a person is not
   standard practice and costs more than it buys here: the binding is a documented property of Google's KMS that every
   user of it relies on; only the owner can write to the database; about 15 readers. Shelfwright's own side is evidenced
   at every seal: the store keeps a key only when KMS's encrypt response has
   `verified_additional_authenticated_data_crc32c is True` (with the plaintext and ciphertext checks;
   `core/claude_keys.py`, the request at lines 302 to 312, the check at 317 to 324). The unrehearsed procedure stays in
   the runbook's optional appendix, for a later explicit decision only.
2. **`Enabled` and `ENABLED` count as on,** as for `CLAUDE_WEB_SECRETS` (kept as recommended).
3. **Switching off answers readers who have a key on with the standard model without asking: accepted.** It concerns
   the operator switching the whole feature off for everyone (the Variable), never one reader's own choice: a reader who
   switches their own key off or removes it in Settings has chosen the standard model themselves. A planned switch-off
   tells readers first; the emergency stop keeps stop-and-ask.

**Residuals:**
- The gate is read at deploy time: changing the Variable does nothing until a deploy runs.
- A switch-off deploy whose live smoke fails is rolled back to the revision before it, which still has the feature on;
  the runbook's emergency stop covers that.
- Between the switch and the owner's announcement, any signed-in reader who opens Settings can paste a key (accepted).
- **The binding against Google's real KMS stays unseen (accepted, decision 1):** that the real service refuses a
  ciphertext with a mismatched binding has been seen only against the fake; every seal confirms KMS received the
  binding, not that it would refuse another.
- **Switching off answers readers who have a key on with the standard model, without a press (accepted, decision 3):**
  the one exception to the owner's rule of 31 Dec. With the gate off (and the allow-list empty) their message is a plain standard turn, with
  no label, and their earlier own-key replies lose the label on reload (`transcript.py` reads it back only while the
  allow-list or the gate is on). It is the operator's deliberate act and the feature is then off as before it existed,
  so the runbook's order for a planned switch-off is: tell readers first, then switch off. The emergency stop (disabling
  the KMS key's versions) keeps stop-and-ask. Nothing is built for it.
- That the key check (`GET /v1/models`) is free is read from the Console by the owner, which can lag.
- **Executed on the build host:** this test file and the other deploy wiring tests. **CI only:** the full unit suite.
  **Not run:** any deploy, any `gcloud` command, the runbook itself.
