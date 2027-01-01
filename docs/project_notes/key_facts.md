# Key Project Facts

This file tracks important project configuration, constants, and environment details.

## Project Overview
- **Project Name**: agentic_librarian
- **Description**: An agentic system for processing reading history and providing personalized book recommendations.

## Local Development
- **OS**: Windows host + WSL2; the dev container is Debian (`python:3.11`).
- **Primary Workflow**: VS Code **Dev Container** (compose-integrated) on a WSL2 clone of the repo. "Reopen in Container" builds the `app` image and starts `db` (pgvector) and `mlflow` together on one Docker network (see `docker-compose.yml` / `.devcontainer/devcontainer.json`, PR #15).
  - **Setup**: `cp .env.example .env` and fill in the DB password + API keys *before* opening the container.
  - **Execution Rule**: Run commands (`pytest`, `ruff`, `python scripts/run_etl_partition.py`) **directly** inside the container. Dependencies are installed `--system` via `uv` from the committed `uv.lock` (extras `dev` + `claude`), with the project itself editable; there is **no conda env** in the container. Rebuild the image after a relock.
  - **DB host**: inside the container the app reaches Postgres at host `db`; from the Windows/WSL host use `localhost` against the published port.
- **Dev MLflow server** (compose `mlflow`): image pinned to `ghcr.io/mlflow/mlflow:v3.18.1-full`,
  matching the `mlflow` client in `uv.lock`; bump both together (the plain `vX.Y.Z` image has
  no Postgres driver, hence `-full`). Its backend store is its OWN database, `mlflow`
  (`MLFLOW_DB`), on the compose Postgres, never the app database: both use Alembic's default
  `alembic_version` table and clobber each other's revision (bugs.md 2026-12-15). The one-shot
  `mlflow-db-init` service creates that database on fresh AND existing volumes and is a no-op
  afterwards. Artifacts are proxied (`--artifacts-destination`, `mlflow-artifacts:/` URIs) into
  `./mlruns`. From the host: `MLFLOW_TRACKING_URI=http://127.0.0.1:5000`; health at `/health`.
  Start just the eval stack with `docker compose up -d mlflow` (pulls in `db` and the init).
  Lean by default: `MLFLOW_WORKERS=1` and `MLFLOW_SERVER_ENABLE_JOB_EXECUTION=false`
  (~0.4 GiB). The stock server ran ~15 processes and ~2.6 GiB, and the Docker VM was killed
  under it on this host. Turn jobs on in `.env` only if you need server-side work (online
  scoring, scheduled issue detection, judges run from the UI). Client-side
  `mlflow.genai.evaluate` does not need them. Traces export asynchronously, so a
  `search_traces` right after `start_span` can miss the newest one.
  Older installs still hold MLflow tables (Default experiment, no runs) in the app database's
  `public` schema; they are inert and were left in place.
- **Legacy (deprecated)**: An earlier machine used a Conda env `agentic_librarian` with `conda run -n agentic_librarian <cmd>`. This does **not** apply in the devcontainer. (Docs paths referencing `Justin.Merrick` are from that machine.)

- **Local db_integration runs (Windows)**: point at Postgres with `POSTGRES_HOST=127.0.0.1`,
  not `localhost` (the container publishes on IPv4 loopback only; `localhost` tries `::1` first
  and every new connection waits ~2s, turning a 7-minute suite into 40+). The compose db's
  `<db>_test` database may be stamped by another branch's migration; set `TEST_POSTGRES_DB`
  to a fresh name, or use a throwaway container:
  `docker run -d --rm --name toread_pg -e POSTGRES_USER=librarian -e POSTGRES_PASSWORD=<any> -e POSTGRES_DB=agentic_librarian -p 127.0.0.1:55432:5432 --tmpfs /var/lib/postgresql/data pgvector/pgvector:pg16`
  with `POSTGRES_PORT=55432 POSTGRES_PASSWORD=<same>` exported.

## Technology Stack
- **Database**: PostgreSQL with `pgvector` (1536 dims for tropes)
- **MLOps**: DVC (Data Versioning), MLFlow (Experiment Tracking). Dagster was retired on 2026-12-29 (ADR-134, GH #190):
  17 packages left the lock and 19 left production (`docstring-parser` and `requests-toolbelt` are now dev-only).
  - **The one-off CSV pipeline** (`orchestration/assets.py`, run by `scripts/run_etl_partition.py <name>` for
    `data/raw/<name>.csv`; nothing watches the folder):
    - `raw_history`: CSV loading and cleaning via `HistoryIngestor`.
    - `enriched_metadata`: Metadata enrichment via `ScoutManager` (mlflow run `enrich_<name>`).
    - `vectorized_tropes`: Trope standardization and storage via `TropeManager` and `persist_enriched_work`,
      as `INGEST_USER_ID` (default: the operator).
- **Interface**: Web UI (Vite/React/Next.js), FastAPI (Backend)
- **AI/LLM**: `google-genai` (Gemini), Google AI Agent SDK, LangChain
  - **2026-12-29 (GH #190):** `google-adk` 2.17.1 (was 2.14.1) and `anthropic` 2.25.0 as a base dependency, the
    ground for Claude models through ADK (`google.adk.models.anthropic_llm.AnthropicLlm`). No agent uses Claude
    yet. ADK 2.15+ needs watchdog 7, which is why Dagster went first (ADR-134).
  - **Nested agent state is not isolated (checked 2026-12-29 in 2.17.1).** The 2.15.0 changelog line "isolate nested
    AgentTool state" is scoped to the BigQuery analytics plugin. `tools/agent_tool.py` still forwards a nested run's
    `state_delta` to the parent (now inside a `try/finally` that always closes the child runner), so the Analyst's
    `output_key="targets"` and the Explorer's `output_key="discoveries"` reach the parent's state as before.
  - **Sessions are deep-copied (from ADK 2.15.0, noted 2026-12-29).** `InMemorySessionService` deep-copies every
    appended event and state delta (`_copy_event`, `append_event`, `_copy_state`). Every session we run is in memory
    (`agents/runtime.py` ~56, `agents/backends/adk.py` ~25, and every nested AgentTool run), so each turn costs some
    extra CPU and memory; not measured. ADK's opt-out is the work-in-progress feature flag
    `IN_MEMORY_SESSION_SERVICE_LIGHT_COPY` (off by default). Watch instance memory after the deploy.
  - **Private ADK couplings to re-check at every ADK upgrade** (both intact in 2.17.1, 2026-12-29):
    `agents/services.py` ~290 `_raised_by_schema_check` reads the traceback for a frame named `validate_schema` in
    `google.adk.utils._schema_utils` with a local `schema`; `agents/metering.py` ~67 reads
    `callback_context._invocation_context`.
  - **The wire is pinned** by `test/unit/test_gemini_wire_requests.py` (snapshot `test/data/chat/gemini_wire_requests.json`,
    taken on ADK 2.14.1 and unchanged on 2.17.1): each agent's first request as ADK's real `Gemini` class hands it to
    google-genai. On Cloud Run (`K_SERVICE` set) ADK 2.17.1 adds `+cloud_run` to the `user-agent` and
    `x-goog-api-client` headers; the snapshot is taken without it.
  - **The mesh on Claude, proven offline (2026-12-29, GH #190 slice 2)** by `test/unit/test_claude_offline_proof.py`: a
    real `AsyncAnthropic` whose HTTP is a scripted `httpx2.MockTransport` (`test/unit/claude_wire.py`), handed to ADK's
    `AnthropicLlm` through `services._gemini`; no source change. Snapshot `test/data/chat/claude_wire_requests.json`.
    1. Declarations: Librarian, Analyst and Critic send Claude the same tool names, order, descriptions and schemas
       (`input_schema` == Gemini's `parameters_json_schema`) and the same system prompt (same sha256) as Gemini;
       `tool_choice` auto, `max_tokens` 8192 (AnthropicLlm's default), `anthropic-version: 2026-10-21`.
    2. Agents as tools: nested Analyst and Critic runs happen, their results come back as `tool_result`, the Librarian goes on.
    3. Parallel calls: both run; one user message carries both `tool_result` blocks, in call order, nothing before them.
    4. Answer format: the Analyst uses ADK's `set_model_response` tool (as on Gemini 3.1 flash-lite); prose still trips
       `_specialist_schema_failure`; an invalid call goes back to the Analyst as a tool result to fix. AnthropicLlm's own
       `structured_output` tool is used only for a schema with NO tools (no chat agent); it reads `response_schema`
       only, so the eval's `CHAT_EXPLORER_LIST` (`response_json_schema`) would be ignored on Claude (read in source).
    5. Thinking: as built no agent sends `thinking` (off); `thinking_budget=-1` gives `{"type":"adaptive","display":
       "summarized"}` and drops temperature with a warning; thinking and redacted thinking go back unchanged in the turn.
       GAP: `LibrarianConversation.asend` puts the thinking text into the reader's reply.
    6. Usage rows: one per call, nested included, right model, reader and conversation. GAP: vendor `gemini`, key
       source `app`, and input = uncached + cache read + cache write (ADK keeps the split on the response).
    7. Explorer: builds; at its first call ADK's `GoogleSearchTool` raises ValueError (not dropped silently), before any
       request, and the whole turn fails.
    8. Keys: none in DEBUG logs (ours, ADK's, SDK's, httpx2's), reprs, usage rows, error text and tracebacks (even rendered with locals), ADK
       spans with content, SDK spans with content, the eval's model facts. GAPS: `ANTHROPIC_CUSTOM_HEADERS` reaches an
       explicit client and its `Authorization` line replaces the key;
       `vars(client)` and `exc.request.headers` hold it. An explicit `base_url` and key do beat the environment.
    9. Errors: 401 -> `AuthenticationError` (1 try); 429 -> ADK's `_AnthropicRateLimitError` (3 tries, docs link in front);
       529 -> `OverloadedError` (3 tries). Retries are the SDK's (2), not `RETRY_OPTIONS`; the SDK sleeps any
       `retry-after` uncapped; `mentions_account_problem` misses Claude's "x-api-key". The turn fails as on Gemini.
- **Protocols**: MCP (Data Access), A2A (Agent Mesh)
  - **Data Access Strategy**: Hybrid (Direct ORM for Flow 1 Ingest; Coarse-Grained MCP for Flow 2 Agents).
  - **Agent Mesh**: 4-Agent Specialist Model (Librarian, Analyst, Explorer, Critic).
- **Testing**: Pytest (Unit, Integration), Playwright (E2E)
- **Containerization**: Docker, Docker Compose
  - **Ports**:
    - Postgres: `5432` (Bound to `127.0.0.1`)
    - MLFlow: `5000` (Bound to `127.0.0.1`); server pinned to the locked client version, backend database `mlflow`
- **Configuration**:
  - `python-dotenv` loads `.env` files.
  - `DB_SSL_MODE`: Support for `sslmode` in SQLAlchemy (e.g., `require`).

## Core Entities
- **Authors**: Bio, JSONB style attributes (pacing, tone, style).
- **Works**: Metadata, Genres, Moods, Tropes (Vectorized).
- **Editions**: ISBN, Format, Page/Audio length.
- **Narrators**: JSONB style attributes (voice diff, accent, etc.).
- **ReadingHistory**: User ratings, notes, completion dates.
- **Suggestions**: Log of agent recommendations with justifications.

## Data Ingestion Assumptions
- **Chronological Density**: The system assumes that raw CSV rows are chronologically clustered.
- **Year Inference**: Dates missing a year (e.g., `4-Jan`) are contextually inferred from the nearest unambiguous date (e.g., `1/7/2020`) using forward and backward fills.
- **Reference Date**: If no contextual year is found, the system defaults to the current year.
- **History source of truth (2026-06-05)**: the DATABASE. Single-title adds happen via
  `add_book_to_history` (conversationally or `librarian add`) and do NOT update the
  DVC-tracked CSVs — accepted drift; `pg_dump` snapshots are the backup. A reader's bulk import
  is the app's own CSV import (`imports/`); `scripts/run_etl_partition.py` is the operator's one-off path
  (ADR-134). Reading history is a log of READ EVENTS: a
  re-read inserts a new row (re-read count = rows per work).

## Production (GCP — Lift 0 live 2026-06-06; Lift 1 multi-user live 2026-06-07)
- **Project**: `agentic-librarian-prod` (us-central1); ADR-047; runbook
  `docs/runbooks/gcp-walking-skeleton.md`; provisioning scripts in `infra/`.
- **Service URL**: <https://librarian-api-hnucndzntq-uc.a.run.app> — Cloud Run
  `librarian-api`, IAM-gated (`--no-allow-unauthenticated`); call with
  `Authorization: Bearer $(gcloud auth print-identity-token)` or
  `gcloud run services proxy librarian-api --region us-central1`.
- **Endpoints**: `/health` (open); `/health/db`, `/history` (caller-scoped), `/works`
  (shared catalog) — all Firebase-gated (Lift 1, ADR-048). `SIGNUP_MODE=invite` on the
  service; invites via `librarian user invite <email>` (runbook
  `docs/runbooks/lift1-multi-user-rollout.md`). Operator account (user #1, the owner's
  Google account; the address is only in the local `.env` as `OWNER_EMAIL`, see Security
  Guidelines) claimed via Google sign-in 2026-06-07; token-minting for
  live tests needs `FIREBASE_WEB_API_KEY` + `FIREBASE_SERVICE_ACCOUNT_ID` (runbook §1).
- **Database**: Cloud SQL Postgres 16 `librarian-sql` (db-f1-micro, 10GB SSD) +
  pgvector; restored 2026-06-06 from `agentic_librarian_FINAL_20260605_014912.sql.gz`
  and verified (326 works / 335 editions / 331 reading_history / 230 authors; 556
  tropes + 508 styles fully embedded). App connects via the `librarian-db-url` secret
  (full `DATABASE_URL`, Cloud SQL unix socket); schema managed by Alembic (Lift 1+).
  Nightly automated backups (09:00 UTC) + 7-day PITR enabled 2026-07-12 (GH #91; codified in
  `infra/02-cloudsql.sh`).
  Engine pools: `pool_pre_ping` + 30-min recycle, 5+2 per engine, one shared engine per API process (GH #102/#94) — 2 instances × 7 = 14 of db-f1-micro's ~25 connections; #123 landed (embeds warmed into the LRU before write/search sessions, so overflow tightened from 5).
  5 unique indexes (authors/narrators case-insensitive name, editions work+format, reading_history, active suggestions), 9 FK indexes (editions.work_id deliberately excluded — uq_editions_work_format's leading column already serves it), 13 timestamptz columns, and `works.deep_enriched_at` live as of the Phase 6.3 migration (`48e3762d6c0c`, GH #95/#97/#108/#109) — see ADR-060 and `docs/runbooks/phase6-3-schema-rollout.md`.
- **Deploys**: automatic on merge to `main` touching `src/**`/`pyproject.toml`/
  `Dockerfile.api` (`.github/workflows/deploy.yml`, WIF keyless); manual redeploy via
  the Actions tab (`workflow_dispatch`). Images in Artifact Registry, tags = git SHAs.
  deploy.yml pins `--memory=2Gi` (ADR-051/GH #89 — was 512Mi drift) and the lifespan migration
  guard (ADR-058) fails the revision if prod's alembic_version is behind the image's head.
- **Async enrichment scaling** (ADR-051, tuned 2026-06-23 after an OOM storm on the first real bulk
  import): Cloud Run `librarian-api` memory = **2Gi** (was 512Mi — too small for the deep LLM scouts);
  Cloud Tasks `librarian-enrich` queue = **max-concurrent-dispatches=4 / max-dispatches-per-second=5**
  (was 1000/500). `librarian-import` queue stays 5/2. Deep tasks share ONE instance (Cloud Run won't
  scale out below its concurrency target of 80), so budget **~½ GiB per concurrent deep scout**; the
  queue's concurrency is the tuning knob (NEVER lower service-wide `containerConcurrency`). **Preserve
  these on any redeploy/queue edit or the OOM 503-storm returns.**
- **Cost guardrail**: $25/mo budget, email alerts at 50/90/100% (~$12–16/mo expected).
- **Request-access sign-up** (GH #165, ADR-065, 2026-12-09; runbook
  `docs/runbooks/request-access-rollout.md`): table `access_requests` (migration
  `d4e5f6a7b8c9`). Routes `GET/POST /api/access-request` (verified Firebase identity, no
  users row) and `GET/POST /api/access-request/decision` (signed token, no session).
  Operator inbox: `shelfwright.app@gmail.com`. Sender (since 2026-12-10):
  `Shelfwright <access@shelfwright.app>` through Resend's SMTP relay
  (`smtp.resend.com:465` implicit TLS, login `resend`, password = Resend API key with
  sending-only access restricted to the domain); the "you're in" email has
  `Reply-To: shelfwright.app@gmail.com` because nothing receives mail at the sender
  address. Needs the Resend DKIM + `send` SPF/MX DNS records on shelfwright.app. Gmail app
  password remains a supported alternative (runbook, last section).
  CLI: `librarian access list | approve <email> | decline <email>`.
  - **Env (plain, set by deploy.yml)**: `APP_BASE_URL=https://shelfwright.app`,
    `SMTP_HOST=smtp.resend.com`, `SMTP_PORT=465`, `SMTP_USERNAME=resend`,
    `ACCESS_REQUEST_MAIL_FROM=access@shelfwright.app`,
    `ACCESS_REQUEST_NOTIFY_TO=shelfwright.app@gmail.com`. Optional:
    `ACCESS_REQUEST_DAILY_EMAIL_CAP` (default 20). `ACCESS_REQUEST_MAIL_FROM` may be
    omitted only when `SMTP_USERNAME` is itself an address (Gmail), which is also the only
    case where `SMTP_HOST` may be omitted.
  - **Secrets (Secret Manager → env, opt-in)**: `SMTP_PASSWORD` ← `librarian-smtp-password`
    (the Resend API key),
    `ACCESS_REQUEST_SIGNING_SECRET` ← `librarian-access-signing-secret` (≥32 chars). Wired
    into `--set-secrets` ONLY when repo Variable `ACCESS_REQUEST_SECRETS=enabled`; never via
    `gcloud run services update --update-secrets` (the next deploy's `--set-secrets` wipes it).
  - **State (2026-12-10)**: LIVE with mail on (`ACCESS_REQUEST_SECRETS=enabled`); verified end
    to end on prod by the operator. DNS for shelfwright.app is hosted at Cloudflare (Resend
    DKIM/SPF/MX records plus `_dmarc` TXT `v=DMARC1; p=none;`).
  - **Unconfigured = off**: requests are stored; no mail; decision links answer 503.
    Never-notified requests are emailed on their requester's next visit once mail works.
- **Claude in the web chat: deploy wiring (GH #190 slice 7 S3, 2026-12-31)**: opt-in behind the repo Variable
  `CLAUDE_WEB_SECRETS`, the same pattern as `ACCESS_REQUEST_SECRETS`. Only `enabled` (GitHub's `==` ignores case, so
  `Enabled` counts) appends `CLAUDE_WEB_ALLOWED_USERS=librarian-claude-web-allow:latest` and
  `CLAUDE_CHAT_API_KEY=librarian-claude-chat-key:latest` to `--set-secrets`, and `CLAUDE_WEB_PRESET=<Variable>` to
  `--set-env-vars` only when the repo Variable `CLAUDE_WEB_PRESET` is one of `economy`, `balanced`, `best`
  (`contains(fromJSON(...))`, which ignores case: `Best` passes and the app refuses it by name). Any other value is not
  passed, so a comma, space or `=` in it cannot inject a setting or a gcloud flag; the app then uses economy. Unset or any other value: the flags are
  exactly the earlier ones (`test_claude_web_deploy_wiring.py` renders the expressions as GitHub does). The list and
  the key never pass through a Variable (public repo, public logs; the deploy action prints its gcloud command).
  Turning the Variable off and redeploying unmounts both: gcloud's `run deploy` reference says of `--set-secrets` "All
  existing secrets will be removed first" and of `--set-env-vars` "All existing environment variables will be removed
  first". A missing or unreadable secret fails the deploy before any traffic moves (Cloud Run checks access at deploy;
  an instance whose secret cannot be fetched does not start), so the old revision keeps serving; for the same reason,
  never disable the `latest` version of either secret while the Variable is on. A switch-off deploy whose smoke fails
  is rolled back to the revision before, which still has Claude on: check the serving revision after. Owner's steps:
  `docs/runbooks/claude-web-chat-switch-on.md`; not before S4 and S5 are merged.

## Frontend Theming (light/dark)
- **Design tokens**: semantic CSS custom properties live in `frontend/src/index.css` —
  `:root` holds the LIGHT palette (values equal the pre-theme colors, so light is unchanged),
  `:root[data-theme="dark"]` overrides for dark. All component CSS uses `var(--token)` (no
  hardcoded hex outside `index.css`). Text-on-color is split by role: `--on-accent` / `--on-danger`
  (dark text in dark mode) vs `--on-badge` (white in both — badges stay medium-dark) for WCAG contrast.
- **Theme control** (`frontend/src/theme.ts`): on load, resolve `localStorage['theme']` else the OS
  `prefers-color-scheme`; `setTheme` sets `data-theme` on `<html>` + persists (storage/matchMedia in
  try/catch). `main.tsx` applies it before render (no flash). ☀/🌙 toggle in the TopBar.
- This token layer is the **foundation for "Visual Identity v2"** (the planned redesign extends it with
  a real palette + type/spacing scales + component restyle).

## CI/CD note (deploy anomaly, 2026-06-17, RESOLVED — durable fix applied 2026-07-12)
- Root cause (diagnosed 2026-06-22, bugs.md): `[skip ci]` from branch commits leaked into squash-merge
  bodies, and GitHub skips ALL push workflows when a skip directive appears anywhere in the HEAD commit
  message. **Durable fix applied 2026-07-12 (GH #90): repo setting → squash title = PR title, message =
  blank** — commit bodies no longer enter merge commits. Recovery for an already-skipped merge remains
  manual `workflow_dispatch` of "Deploy to Cloud Run".
- The related #89 drift (deploy.yml pinning 512Mi) was fixed the same day: deploy.yml now pins
  `--memory=2Gi` (see the Deploys bullet above).

## Dependencies are locked (ADR-066, 2026-12-09)
- **Source of truth**: committed `uv.lock`. CI (lint.yml), the deploy test gate (deploy.yml), the prod
  image (`Dockerfile.api`) and the dev image (`Dockerfile`) all install exactly it; none resolves fresh.
  `pyproject.toml` ranges are intent + known-bad caps only (`mcp<3`, `sqlalchemy<2.1`, `firebase-admin>=7`, `pandas>=3.0`).
- **Local env**: `uv sync --locked --extra dev --extra claude` (creates `.venv` on Python 3.11 per
  `.python-version`). Prod installs no extras.
- **Upgrade**: `uv lock --upgrade-package <name>` (or `uv lock --upgrade`); after editing
  `pyproject.toml`, `uv lock`. Commit `pyproject.toml` + `uv.lock` together and read the lock diff for
  unrelated packages moving. CI fails on a stale lock (`uv lock --check`).
- **uv version**: pinned to one exact release in lint.yml, deploy.yml, Dockerfile.api and Dockerfile
  (currently 0.13.13); bump all four together — `test/unit/test_dependency_lock_wiring.py` enforces it.
  `astral-sh/setup-uv` is SHA-pinned (v10.4.2).
- **Image builds in CI**: `.github/workflows/images.yml` builds the prod and dev images (and smokes the
  prod one) on PRs that touch `pyproject.toml`, `uv.lock`, a Dockerfile, `.dockerignore` or the frontend
  package files. Nothing is pushed.
- **Nothing auto-upgrades** (no Dependabot/Renovate yet): security fixes arrive only on a relock.
- **Deploy trigger**: `uv.lock` is in deploy.yml's `paths:` — merging a lock-only change deploys.

## Automated PR review (ADR-064, 2026-12-09)
- **Workflow**: `.github/workflows/claude-review.yml` ("Claude PR Review") — Claude reviews every
  non-draft, same-repo PR on open/push and posts one summary comment (updated in place) plus inline
  comments, as `github-actions[bot]`. Replaces Gemini Code Assist (sunset 2026-07-17).
- **Secret (name only)**: repo Actions secret `CLAUDE_CODE_OAUTH_TOKEN`, generated with
  `claude setup-token`; usage counts against that Claude subscription. Missing secret = red check
  with a "Claude review not configured" error. Fork and Dependabot PRs are skipped (no secrets).
- **Read-only by construction**: `contents: read` + `pull-requests: write`, strict tool allowlist.
  Findings never fail the check; only infrastructure errors do.
- **Action pin**: `anthropics/claude-code-action` by commit SHA (v1.0.296). Bump by hand:
  `gh api repos/anthropics/claude-code-action/commits/v1 --jq .sha`.

## Monitoring, alerts and rollback (ADR-067, GH #114, 2026-12-09)
- **Defined in the repo, applied by hand**: `infra/10-monitoring.sh` (idempotent; `--dry-run` reads
  and prints, `--render-only` is offline) creates one email notification channel, the uptime check
  `shelfwright-health` (HTTPS `shelfwright.app/health`, every 5 min, 30 s timeout, SSL validated)
  and the alert policies in `infra/monitoring/policies/*.json`. Alert address = operator-supplied
  `ALERT_EMAIL`; it is stored only in the channel, never in the repo.
- **Policies (key = file name = `policy_key` label)**, fifteen in the repo: `uptime-health`,
  `uptime-ssl-expiry`, `run-5xx-ratio`, `run-memory`, `run-instance-terminated`,
  `run-revision-failed`, `tasks-queue-depth`, `tasks-attempt-failures`, `sql-disk`,
  `sql-connections`, `sql-cpu`; since 2026-12-14 `gemini-search-queries-daily` and
  `gemini-model-rerouted` (ADR-089); since GH #322 `hardcover-key-refused` and
  `hardcover-fill-gave-up` (ADR-107, below). Four log-based metrics in
  `infra/monitoring/log-metrics/`. Thresholds, sources and what to do for each:
  `docs/runbooks/monitoring-alerts.md`.
- **Change an alert**: edit the JSON, merge, re-run the script (updates in place). Silence with
  Snooze in the console, not by disabling (the next apply re-enables). The script never deletes.
- **Rollback**: `gcloud run services update-traffic librarian-api --region us-central1
  --to-revisions REVISION=100`; release with `--to-latest`. Full procedure, migration
  interplay and Cloud SQL restore/PITR: `docs/runbooks/rollback.md`.
- **deploy.yml**: records the serving revision, deploys, runs `update-traffic --to-latest`, and
  routes traffic back automatically if the live smoke fails (job stays red). A database ahead of
  the code is tolerated by the ADR-058 guard; behind is not. Migrations are never undone by it.
- **min-instances = 0** (pinned in deploy.yml). `min-instances=1` at 1 vCPU / 2 GiB is $19.71/month
  at published idle rates; the uptime probes keep an instance warm most of the time for free.
- **Status**: APPLIED to prod 2026-12-10 with the ops mailbox as `ALERT_EMAIL` (1 channel, 1
  uptime check, 11 policies, all enabled). Email delivery was confirmed with a temporary
  always-true policy, since deleted. Not yet observed: the two log-match policies firing on a
  real event. Rollback and restore are unrehearsed (`rollback.md` section 6).
- **Hardcover alerts (ADR-107, GH #322; in the repo since 2026-12-25, NOT applied until the
  owner runs `infra/10-monitoring.sh`)**: every failed request made through
  `APIScout._make_request` (all of Hardcover's requests and the Google Books search; NOT Open
  Library or the ISBN cross-check, which use `_fetch_json` and write nothing) writes one JSON
  line, `jsonPayload.message="scout_request_failed"`, with `source` (`HardcoverScout`,
  `GoogleBooksScout`), `kind` (`auth_refused` for 401/403, `rate_limited` for 429,
  `server_error`, `http_error`, `timeout`, `connection`, `bad_body`, `not_graphql`, `other`)
  and `status`; never a URL or key. Metrics `hardcover_request_failed` (label
  `kind`) and `edition_fill_gave_up` (label `reason`). `hardcover-key-refused` fires on one
  `auth_refused` line in an hour, `hardcover-fill-gave-up` on one fill given up for
  `hardcover_unavailable` in an hour: Hardcover did not answer the fill's sixth and last run
  (as a rule none of the six, over 5 minutes or more; rarely the earlier redeliveries failed
  for another cause, since the queue's count includes those). A rate limit pages only by being
  there on a fill's last run. Apply steps, the end-to-end check and the rollback: runbook
  `monitoring-alerts.md` section 2. Not seen: an expired key before its first use, a failure inside a
  GraphQL answer, a deployment with no key. Replacing the key (secret
  `librarian-hardcover-key`, then a new revision): runbook `monitoring-alerts.md`,
  `hardcover-key-refused`.

## To Read list (ADR-070, GH #160/#129, 2026-12-10)
- **Table**: `to_read` (state `saved | reading | finished | removed`; source
  `chat | reader | import`). One active row per (user, work): `uq_to_read_active`.
- **Only writer**: `agentic_librarian/toread/service.py`. Add a save path by calling
  `service.save`; never construct `ToRead` elsewhere (a unit test enforces it).
- **Finishing a book** is `two_phase.add_read_event`, which also resolves the list entry.
- **Routes**: `GET/POST /api/to-read`, `POST /api/to-read/{id}/start | put-back | remove |
  restore | finish`. Unknown `/api/*` paths now answer a JSON 404 instead of the SPA shell.
- **Formats** are exactly `ebook`, `audiobook`, `paperback`, `hardcover`. New code never
  writes "Unknown". Migration `f6a7b8c9d0e1` (GH #81) makes the database refuse anything
  else on `editions.format` and `to_read.format` (NULL allowed). The repository's head is
  now `7178d520873c` (see "Style tags" below).
- **Migration**: `e5f6a7b8c9d0`, applied to prod 2026-12-11 (prod's head until
  `f6a7b8c9d0e1` is applied). It also
  carries the columns #163 and #68 use, so PRs #186, #188 and #194 needed no migration.
- **Status**: LIVE on prod since 2026-12-11 (#185, #186, #188, #194).
- **Removing a book is neutral** (#163 deleted the transitional writes): it never touches
  `suggestions`.
- **Frontend**: `views/ToReadView`, `components/ToReadCard | FinishStep | FormatStep |
  AddToReadForm`; "new since last visit" key is `seen:toread`. The QC harness opens on To Read
  (`qc.html#/history` for another view, `?empty=1` for the empty state).

## Rating past books (ADR-121, GH #334, 2026-12-28)
- **Endpoints**: `GET /api/history/unrated?limit=&offset=&skipped=` (one row per book, in the order to ask;
  counts of books `rated`, `unrated`, `skipped`; `limit=0` = counts only), `POST
  /api/history/{id}/skip-rating`, and `PATCH /api/history/{id}` with `{"rating": n | null}`. History rows
  carry `read_number` and `read_count`. Statements: `api/history_reads.py`.
- **Column**: `reading_history.rating_skipped_at` (migration `a3b4c5d6e7f8`), `deferred` in the model: an
  entity load does not have it, so name it explicitly in a statement that needs it.
- **Frontend**: `components/StarRating` is the one star control; `lib/ratingStore` holds ratings on their
  way to the server (`RatingsProvider` in `AppShell`; tests wrap a view in `test/withRatings`). A view that
  writes a rating another way calls `store.whenSent(id)` before and `store.forget(id)` after.
- **Browser storage**: `rating-line-hidden`, `rating-screen-used`.

## Why this rec (ADR-072, GH #68, 2026-12-10)
- **Columns**: `suggestions.because_tropes` (JSONB list of catalog trope names, max 3, NULL
  never `[]`) and `suggestions.because_title` (a catalog title from the reader's history, or, if not in history, on their To Read list).
  Written only by `pitches.service.record_pitch`, after `validate_because`.
- **Not stored**: `because_kind` (`loved` 4-5 stars / `read` unrated or 3 / `saved` on the To Read
  list (saved or reading), never read / `null` 1-2 stars or no longer in history or on the list;
  history decides whenever the book is in it, so a read-and-saved book is never `saved`). `api/to_read._entry_payload` derives it on every read through
  `pitches.history_titles` + `because_line`; `because_title` is null in the payload whenever
  the kind is.
- **Entry payload**: `because_tropes` = stored names still on the work, in ranked order;
  they come first in `tropes` (5 total). The card renders `tropes` as given.
- **Tool fields**: `RecommendationPick.because_tropes: list[str] = []`,
  `because_title: str = ""` (plain types on purpose, see ADR-072).
- **Where the Librarian gets trope names**: every item of `get_recommendation_candidates`,
  `search_internal_database`, `get_to_read_list` and `recall_pitches` carries `tropes`
  (`mcp.server.tool_trope_names`: top 5 in display order, fallbacks excluded, names over
  60 characters skipped). Changing that list's shape changes what `because_tropes` can match.
- **QC harness**: To Read fixtures t1 (loved + highlights), t2 (read + highlights), t3
  (highlights, no line), t8 (very long because-title), t4/t5/t7 (no because-data).

## Pitch memory and Save from chat (ADR-071, GH #163, 2026-12-10)
- **Only owner of `suggestions` rules**: `agentic_librarian/pitches/service.py`. Statuses new
  code writes: `Suggested`, `Dismissed`, `Cleared`. Ask "may this book be offered?" through
  `excluded_work_ids` / `block_reason`; never filter `suggestions.status` elsewhere.
- **Cooldown**: env `PITCH_COOLDOWN_DAYS` (default 60, read per call). Not set in
  `deploy.yml`. To change it, add it there: the deploy replaces the whole env, so a value
  set by hand on the Cloud Run service is lost at the next deploy.
- **Turn context**: `core/turn_context.py` (`as_turn`, `get_turn`), set in `chat/turn.run_turn`
  beside `as_user`. `messages.turn_id` (assistant rows only) = `suggestions.turn_id`.
- **Chat stream events**: `conversation` (first, GH #264), `activity`*, `text`,
  `recommendations` (only when the turn presented books), `done`; or `error`.
- **Routes**: `POST /api/pitches/{id}/dismiss | undismiss`; `POST /api/to-read` also takes
  `{pitch_id}`. `GET /api/conversations/current` adds `recommendations` to assistant
  messages that presented books.
- **Librarian tools**: `present_recommendations`, `recall_pitches`, `save_to_read`,
  `get_to_read_list`; `log_suggestion` is one-shot only. Tool descriptions on both backends
  are the function docstrings (`claude_tools._doc`).
- **App note**: `chat/thread_note.py`; prefixed in `chat/turn.run_turn` (built, failing open,
  in `chat/turn.plan_turn`); never stored. Its exact text is pinned in `test/unit/test_thread_note.py`.
- **Frontend**: `components/ChatBookRows` under the assistant bubble in `views/ChatView`.
  QC harness: `qc.html#/` opens Chat with a row in every state; `?saveslow=1` and
  `?savefail=1` hold or fail Save.

## Style tags (ADR-076, GH #72/#82/#178, 2026-12-12)
- **Migration**: `a7b8c9d0e1f2` (down revision `f6a7b8c9d0e1`), applied BEFORE its PR merged
  (ADR-058; `docs/runbooks/style-tags-rollout.md`). Additive: eight new tables, no existing
  table altered. Then `b8c9d0e1f2a3` (ADR-079): nullable `style_scout_records.prompt_versions`;
  migrate before merging (`docs/runbooks/style-rescout.md`, "Prompt files and versions").
- **Legacy style tables ARCHIVED (ADR-087, 2026-12-13)**: migration `7178d520873c` (post-deploy:
  deploy the code first, then migrate; runbook "Retiring the legacy style tables") moves
  `styles`, `author_styles`, `narrator_styles`, `work_styles` to schema `archive`, data intact,
  live-table FKs dropped. **Retention until 2027-06-15** (`RETENTION_UNTIL` in the migration;
  a COMMENT on each table); dropping needs the owner's approval, GH #223. No ORM model; only
  `db/legacy_styles.py` names them (the maintenance tools' pre-migration refusal).
- **Prompt files (ADR-079)**: the style scout's 12 prompts are
  `style_vocab/prompt_files/*.md` with `version:` front matter; `prompt_files/manifest.json`
  pins a sha256 per (file, version). Change a prompt = edit, bump the version, run
  `python -m agentic_librarian.style_vocab.prompt_store --update-manifest`. Each scout record's
  `prompt_versions` names the versions its scout sent; NULL = before versioning.
- **Tables**: `style_fields` (23 rows), `style_vocabulary` (151 seeded tags; scopes `book`,
  `narrator`, `edition`), `work_style_tags`, `author_scouted_style_tags` (the scouted
  prior), `author_style_tags` (the blended profile, derived), `narrator_style_tags`,
  `edition_style_tags`, `style_scout_records`.
- **Only writer**: `agentic_librarian/style_vocab/service.py` (`store_scout`,
  `recompute_author_profile`). It makes no model, network or embedding call.
- **Readers (ADR-077, ADR-087)**: `style_vocab/reads.py`. A work with a `tagged` scout record
  is read from its tags; any other work has NO style (the legacy fallback was retired with
  the tables). Analysis radar = scale positions only, no embedding call.
- **Writers (ADR-078, ADR-087)**: `STYLE_SCOUT_MODE` = `tags` (default, also unset) | `off`
  (stops the paid scout); `legacy`/`both` are refused at API startup (the revision fails).
  Set in prod ONLY through the repo Variable of the same name plus a redeploy (deploy.yml
  `--set-env-vars` wipes anything set out of band; its default is `tags`). In `tags`
  a deep pass that returns `done`/`redirected` (and an audiobook edition completion)
  enqueues `POST /internal/style-scout/{work_id}` on the enrich queue: scouts the work, its
  audiobook editions, authors and narrators that have no scout record. Models:
  `STYLE_RESEARCH_MODEL` (grounded), `STYLE_CLASSIFY_MODEL` (ungrounded); both default to
  `GROUNDING_MODEL` (`gemini-3.5-flash-lite` since ADR-089); not set by deploy.yml. Time budget `STYLE_SCOUT_TIME_BUDGET_SECONDS` (150).
- **Re-scout / sweep / rollback**: `scripts/rescout_styles.py` (`--dry-run` | `--apply
  --report` with `--max-calls` and `--max-grounded-calls` | `--sweep`) and
  `scripts/rollback_style_tags.py`; procedure, pricing (checked 2026-12-12) and estimates in
  `docs/runbooks/style-rescout.md`. Intervals: `STYLE_RESCOUT_THIN_RECENT_DAYS` 30,
  `STYLE_RESCOUT_THIN_OLDER_DAYS` 180, `STYLE_RESCOUT_SEARCH_FAILED_DAYS` 7,
  `STYLE_RESCOUT_RECENT_WORK_YEARS` 1. Apply lock: advisory namespace 173.
- **Re-scout Cloud Run jobs (ADR-081)**: created by `infra/11-style-rescout-jobs.sh` (names in
  `infra/00-config.sh`). Bucket `gs://agentic-librarian-prod-style-reports` (reports only;
  not the backups bucket). Jobs `style-rescout-apply` (reads
  `.../style-rescout/approved/catalog.json`; pin `STYLE_RESCOUT_EXPECT_REPORT_SHA256`, created
  `unapproved`; 1,200 grounded / 9,600 calls a run; 20 h timeout) and `style-thin-sweep`
  (writes `.../style-rescout/sweep/sweep-{stamp}.json`; 4 h); `--max-retries 0`, 1 vCPU, 1 GiB.
  SAs `style-rescout-job@` (Cloud SQL client, two secrets, the bucket) and
  `style-rescout-scheduler@` (`roles/run.jobsExecutor` on the two jobs). Triggers
  `style-rescout-apply-daily` (00:30 America/Los_Angeles) and `style-thin-sweep-weekly`
  (Mondays 01:30), both created PAUSED. Logs: Cloud Logging, resource `cloud_run_job`.
  deploy.yml moves both jobs to each verified image.
- **Grounding billing**: Gemini 2.5 per grounded prompt (1,500/day free, then $35/1,000);
  Gemini 3+ per search query (5,000/month free, then $14/1,000).
- **Enforced schema + search is Gemini 3/4 only**: `response_json_schema` combined with the
  `google_search` tool is supported only on Gemini 3 and 4 series models (Gemini API
  structured-output docs, checked 2026-12-12). The research note's format is still requested
  in the prompt only; the scouts asked for 2.5 Flash but were answered by 3.5 Flash-Lite
  from 2026-12-01 (ADR-089). Enforced schema + search is re-tested under GH #193 part B.
- **Matching weights**: evidence 1.0, memory 0.6, author profile 0.3 (constants in
  `reads.py`).
- **Tag embeddings**: `python scripts/embed_style_vocabulary.py [--apply]` (dry run by
  default; idempotent). Needed for free-text style requests once works are tagged: ONE
  approved book tag without an embedding leaves every free-text style request unmapped.
  Every accept (owner `decide`, discriminator) embeds the tag after commit; a failure warns
  and keeps the approval; each discriminator run first embeds any approved tag still without
  one. Run the command after any migration that inserts or approves tags (ADR-085 amendment).
- **Readers see `approved` tags only**; a `proposed` tag is linked but invisible. Every link
  carries `evidence` or `memory`. There is no "disputed" state.
- **Changing the seed** (`style_vocab/vocabulary.py`) needs a migration:
  `test/unit/test_style_tags_migration.py` fails until the two agree.
- **Tests**: the per-test database reset truncates the vocabulary and re-inserts the seed
  with the migrations' own inserts (a7b8c9d0e1f2 `insert_seed`, then d0e1f2a3b4c5 `apply_seed`):
  155 tags at head.
- **Vocabulary decisions (ADR-085)**: `scripts/style_vocabulary.py list | run [--dry-run] |
  trial --input F [--estimate] [--from-db] | decide | remove | digest [--dry-run]`
  (`python -m agentic_librarian.etl.style_vocabulary` in the image). Only `service.decide` /
  `service.remove` change a tag's status; each appends to `style_vocabulary_decisions`
  (append-only, trigger-enforced). Accepted tags are live at once; the classify and memory
  prompts read the database's vocabulary. `performance_type` is a closed list (10 tags, max 4).
  Decision lock and discriminator-run lock: advisory namespace 85. Run cap 50 grounded calls;
  a deferred proposal waits 3 days.
- **Vocabulary Cloud Run jobs (ADR-085)**: `infra/12-style-vocabulary-jobs.sh`. Jobs
  `style-vocab-discriminator` (daily 03:00 America/Los_Angeles, 2 h) and `style-vocab-digest`
  (Mondays 08:00, 10 min), triggers `style-vocab-discriminator-daily` and
  `style-vocab-digest-weekly` created PAUSED. SAs `style-vocab-job@` (Cloud SQL client;
  `librarian-db-url`, `librarian-gemini-key`), `style-digest-job@` (Cloud SQL client;
  `librarian-db-url`, `librarian-smtp-password`), `style-vocab-scheduler@`
  (`roles/run.jobsExecutor` on the two jobs). The digest job's mail settings are copied from
  the live service by the setup script; the digest goes to `ACCESS_REQUEST_NOTIFY_TO`.
- **Deleting a work, author, narrator or edition that has tags fails** on a foreign key by
  design. The works merge, contributor dedup and constraint dedup gate carry or drop tags
  first (`etl/style_tag_merge.py`: the survivor keeps its own; with none it takes the
  loser's) and recompute author blends; the format cleanup still refuses such a merge.
- **Author-credit repair (ADR-082, GH #203)**: `scripts/repair_author_credits.py` splits
  combined author rows, merges near-duplicate authors on one work and removes operator-named
  contributor links (runbook `docs/runbooks/author-credit-repair-203.md`). A combined row's
  style data is deleted, never moved; a merge follows the rule above. Apply lock: advisory
  namespace 203; it refuses while the re-scout's lock (173) is held.
- **Rebuild a work's details (ADR-109, GH #230)**: `scripts/rebuild_work_details.py`
  (`etl/work_rebuild.py`, runbook `docs/runbooks/work-rebuild-230.md`, NOT REHEARSED). For
  operator-named work ids: dry run asks Hardcover, Google Books and Open Library (no model)
  under each Author credit as stored, keeps answers in a local `--checkpoint`; apply replaces
  year, description, genres and moods, deletes trope links and the work's and editions' style
  rows, clears edition details and narrator links (rows kept), resets `deep_enriched_at`;
  never changes contributors. Plans only when Hardcover's own record gives a real description
  and a genre beyond a broad label; leaves another edition (adapter, illustrator, comics genre,
  disagreeing years; works-file flag `accept-other-edition`), twins and pending merges alone. Hardcover paced at 3 s (floor 2).
  `--queue` sends fills (every 30 s) then deep passes (10 min
  later, every 60 s). Apply lock: advisory namespace 230; refuses while lock 173 is held.
  Costs: dry run 5 requests a one-credit work (Hardcover 2, at worst 4); a deep pass about
  2 cents plus the style scout it requests.

## Catalog sources and the ISBN cross-check (ADR-075, ADR-083, GH #145/#201)
- **Order** in the fast, format-completion and Flow-1 managers: Hardcover, Google Books, Open
  Library (`scouts/open_library.py`). Each record passes `record_guard.judge_record`; a
  refused record is discarded whole.
- **Open Library** (no key; checked 2026-12-13, docs https://openlibrary.org/developers/api):
  - Search: `GET https://openlibrary.org/search.json?title=&author=&fields=&limit=` (one doc
    per work). Editions: `GET /works/{OLID}/editions.json?limit=`. ISBN:
    `GET /search.json?isbn=` (the matched edition under `editions.docs`).
  - Limits: 1 request/s unidentified, 3/s with a User-Agent naming the app AND a contact
    email or phone.
  - Contact: env `OPEN_LIBRARY_CONTACT`, from the repo Variable of the same name via
    deploy.yml (NEVER written in the repo). Set: UA `Shelfwright (https://shelfwright.app;
    <contact>)` at 3/s (0.34 s apart). Unset/empty/not an address: `Shelfwright
    (https://shelfwright.app)` at 1/s. One function, `open_library.identity()`, decides both.
    Change it with the Variable plus a redeploy (an out-of-band env change is wiped).
  - Self-protection: skip a request whose turn is >2 s away; pause all Open Library calls 30 s
    after a timeout / refused connection / 5xx / 401 / 403 / answer >6 s; after a 429 for
    Retry-After (1-300 s, default 60). Other 4xx fail one call only. No resend on a 5xx.
- **Cross-check** (`scouts/isbn_check.py`): agreed by two sources = stored, no call; else
  looked up at Open Library, then Google Books (never the supplier, never for an audiobook,
  never after Open Library skipped its own turn), at most 2 lookups;
  confirmed = stored, refuted (another title or a derivative, judged against the asked title
  and the supplying record's titles) = dropped, anything else = stored unconfirmed. Log lines:
  `ISBN ... agreed by`, `confirmed by`, `dropped (`, `kept unconfirmed`.
- **Light requests** (Open Library and lookups): 1 retry of connect/5xx, no retry of a slow
  read or 429, timeouts 3.05 s connect / 5 s read. Unit tests cannot reach the network
  through `APIScout._send` (test/conftest.py).
- **Live checks**: `scripts/scout_smoke.py` (operator only; needs the Hardcover and Google
  Books keys) runs all three sources and the cross-check.

## Series and positions (ADR-104, GH #300; first PR of slice 1, 2026-12-24)
- **Tables** (migration `e1f2a3b4c5d6`, additive): `series` (identity `hardcover_series_id`
  when set, else `match_key` inside one author's books; `alias_keys`; `order_*` columns, see
  "Whether a series' order matters" below; a row with no decision counts as "order matters")
  and `work_series` (one row per
  work and series: `position` / `position_end` as `numeric(7,2)`, `position_text`,
  `is_compilation`, `source` in hardcover / open_library / title_label / operator,
  `agreed_with`). No ON DELETE action on either foreign key; no relationship from `Work`.
- **Only writer**: `series/service.py` (`write_work_links`; advisory lock namespace 300).
  Rules: `series/names.py` (the key, the label, positions, Open Library's shapes) and
  `series/compare.py` (label against Hardcover; two of three with Open Library).
- **Who gets links**: a book ADDED by the fast pass (`two_phase._plan_series`, then persist).
  Existing works have none until the links backfill is applied in prod (the tool is below;
  its dry run and apply are the owner's to approve).
- **What a stored title looks like** (ADR-129): without its series, "Fourth Wing". A label stays only where the
  links do not say it: another place or series, none, or a title that would then be volume 1 ("Saga (Saga, #2)"), or
  the title of another work of the author. A new book loses its label in the transaction that stores its links
  (`series/stored_title.py`); the books from before lose it by `scripts/retitle_works.py`
  (runbook `retitle-works.md`; NOT applied in production as of 2026-12-29). Both forms can be asked for: the lookup finds
  the book under either, and asks the links when a label names another volume.
  - Never read a series or a number out of a stored title. Ask `work_series`; `stored_title.series_names` gives the
    names, `display.read_links` the links.
  - `import_rows.raw_title` keeps the reader's own words. `suggestions.because_title` keeps the title a card named,
    in either form.
- **Alternative titles** (ADR-136, GH #373 slice 1): `work_alternative_titles` (migration `b4c5d6e7f8a9`) holds other
  titles a book is known under ("The Final Empire" for "Mistborn"), added only by the owner through `also` lines of
  `scripts/retitle_works.py` (runbook `retitle-works.md` section 6; NONE in production as of 2026-12-30). The lookup
  (`two_phase.find_work_matches`) compares them exactly like the stored title; a stored-title match ranks first; each
  match through one writes an `alternative_title_match` stdout line (work id, title asked). The shown title is always
  the stored one.
  - Read it only after `enrichment/alternative_titles.readable(session)`, column-explicit; no relationship from `Work`.
  - A new reader of titles (chat checks, library search, works merge) treats an alternative title as a title, by the
    same rule (slices 2 and 3), never a rule of its own; no source's list of other titles is evidence.
- **Sources**: Hardcover's `book_series` block in the scout's book request (every link; the
  canonical series of a duplicate row); the title's Goodreads-style label; Open Library only
  to settle a disagreement (its search's `series_name`/`series_position`, its editions'
  `series` text, then one `GET /works/{OLID}.json` for `series:` subjects, asked only when a
  label names a series Hardcover does not list and nothing else bears on it). Google Books
  carries no series field (checked 2026-12-24 with the app's key).
- **`source` on a link** says who gave its place: a position the label supplied for a series
  Hardcover listed without one is `title_label` on a row whose series has a Hardcover id.
- **Works merge**: moves, drops or replaces a loser's links (`etl/series_link_merge.py`);
  of two links to one series the stronger is kept (`series.service.link_rank`: operator,
  settled, Hardcover, label; an operator's or settled link is never deleted for a weaker
  one). Never merges two works at different positions of one series
  (`works_conflict_blocked`), nor a compilation with a single volume of one series, placed
  or not ("a compilation beside a single volume"). Report token block `v3`; a link token
  carries both links.
- **One book under two titles** (ADR-120): the works-merge plan lists works of one author at the same main
  volume of one series (`works_same_series_position`, report only; `--promote-pair` merges a pair).
  Production held one pair on 2026-12-28, a wrong one: "Ender's Game" / "Earth Unaware"; do not promote it. A
  lookup never uses a held work under another title: that was built and taken out (branch
  `parked/300-reuse-under-other-title`).
- **Log lines**: `series dispute(s) left open` (a book stored without series, or without one
  series), `series links not stored for work` (the write failed or the tables are missing;
  the book was kept).
- **Rollout**: `docs/runbooks/series-store-rollout.md` (migrate before merge).
- **Links backfill and corrections** (ADR-105, second PR of slice 1, 2026-12-24):
  `scripts/backfill_series_links.py` (`etl/series_backfill.py`), runbook
  `docs/runbooks/series-links-backfill.md`. Dry run: asks Hardcover about every work under
  each Author credit (at most three; the accepted records must be one Hardcover book), Open
  Library only where the title's label disagrees; answers kept in a local `--checkpoint`
  file (JSON lines), so a stopped run continues; report JSON under `data/reports/` or
  `gs://`. Apply: `--apply --report <r> --expect-report-sha256 <sha>`, no network request,
  advisory lock namespace 301, both series tables locked. Corrections file
  (`--corrections`, `--corrections-only`): `set <work> <series> <place> [compilation]`,
  `remove <work> <series>`; a `set` writes an `operator` link. Keep ONE corrections file and
  pass it to every dry run: a removal is recorded nowhere else (a links dry run refuses
  without `--corrections <file>` or `--no-corrections`).
- **Who is linked**: only a work whose Hardcover record lists the Author credit asked under
  (`ScoutManager.supporting`); never a work whose title ends in a bracket the label reader
  cannot read (unless Hardcover's record carries that title in full); never a label that
  could be either of two Hardcover series of its name.
- **A trial may be applied first** only when the dry run's summary says `Safe to apply
  before a full run: yes`: it plans no link without a Hardcover series id, and holds no
  work that will be asked about again (`hardcover_failed`, `stale_answer`, `not_settled`,
  an Open Library answer the checkpoint does not reuse).
- **Author names in the record guard** (`record_guard.author_listed`): the same words, or
  the same spelling by persist's author-row rule (`persist.same_author_spelling`: "CG Drews"
  is "C.G. Drews"; "Jo Walton" is not "J. O. Walton"). It is narrower than the catalog
  lookup's author fold (`two_phase._author_key`). The merge keeps one spelling per person
  and role: the one asked for.
- **Which names the merge stores** (GH #399, ADR-075 amendment): the Author asked for always;
  Hardcover's credits with their roles (no role = Author); a name from any other source
  (judged as giving no roles: `SOURCES_WITH_ROLES` holds Hardcover alone) by, in order:
  Hardcover's role first (author/coauthor/...writer vouches; foreword/introduction/afterword,
  then translator/editor/narrator/cover artist veto; others neutral); then being the one
  listed person the guard's `author_listed` matches to the asked author (or a part of a
  joined asked credit), no shorter than it; then the other roleless source listing them too.
  A blank asked author: no judging. The rest are dropped and counted, with the reason, in a
  `... left out of the credits ... (GH #399)` warning.
- **Locks**: the apply holds `series` and `work_series` in SHARE ROW EXCLUSIVE for a few
  statements (bulk inserts, 500 rows each). The live write path's series writes wait at most
  3 s for a lock (`series.service.SERIES_LOCK_WAIT`), then the book is stored without links
  and logs `series links not stored for work <id>: the series tables were locked ...`.
- **Whether a series' order matters** (ADR-111, GH #300): `scripts/decide_series_order.py`
  (`etl/series_order.py`), runbook `docs/runbooks/series-order.md`. Only writer of the five
  `order_*` columns: `series/order.py` (a model decision, `data` or `scout`, only on a row
  nobody decided and not ruled out; the owner on any row, naming the decision he replaces).
  Data rule: Hardcover's series-side request (`series(where: {id})` with `book_series`
  `distinct_on: position`, no compilation, no merged or partial book; checked live
  2026-12-26): a universe list has >= 4 main volumes (whole position >= 1, not a compilation,
  one a position) and more than half of them are main volumes of a series with a smaller
  `primary_books_count`. The scout: `scouts/series_order_scout.py`, prompt
  `scouts/prompt_files/series_order.md`, answer shape `SeriesOrderAnswer` (matters /
  does_not_matter / unsure + one line), never shown the rule's verdict. Disagreements and
  unsure answers keep both answers in `order_evidence` and wait for the owner
  (`--set-order <series> on|off|clear "<reason>"`, through the same report and apply).
  Apply: advisory lock class 302, `series` ROW EXCLUSIVE, named rows FOR NO KEY UPDATE in id
  order, calls nothing; `--settle-check --report <r>` is the free re-check. `--limit 20` is the
  paid trial (a question can cost two billed calls); its `summary.run.usage_pricing_these_answers`
  is what its answers cost, reused ones included (no usage rows: an operator run has no user).
  `clear` asks afresh (kept answers from before it are not reused). Gemini enforces the answer
  shape; another backend needs `--allow-prompt-json-scout`. Series with no work are not asked.
- **A new series' order is decided by itself** (ADR-119, GH #300; runbook section 9):
  `two_phase.enrich_fast` queues `POST /internal/series-order/{series_id}` (enrichment queue, no new
  setup) for each series of a new book that has no answer, after the commit: one task a series a UTC day
  (by its name), due 1 to 2 hours later. The task (`enrichment/new_series_order.py`) claims the row
  (`order_evidence.asking`, one hour), asks with no session open through the order report's own request,
  question and plan, and writes through `series/order.py`. A failure before the question comes back (503,
  five redeliveries); from the question on every outcome is final, so one task pays for one question. Any
  failure leaves the row as it was, and the order report or a book of a later day asks. A series the owner
  cleared waits for the report. About 0.02 cents a series, one usage row an answered call for the reader
  whose book it was. One `series_order` log line a run. The report lists what it decided
  (`decided_by_new_series_tasks`) and what waits for the owner (`waiting_from_earlier_runs`).
- **Hardcover limits** (its docs, read 2026-12-24, not measured): 60 requests a minute,
  5,000 a day on the free plan, shared by the app and every operator tool on the same key.
  The backfill paces at 1.2 s (about 50 of the 60 a minute while it runs) and stops at
  3,000 requests a RUN by default; two runs on one day can pass the daily limit.
- **The owner's rulings** (ADR-110, 2026-12-25; runbook `docs/runbooks/series-rulings.md`):
  lines of the same corrections file, same gate. `link <work> <hardcover:ID|-> <place>
  <name>` (creates the row if none), `name <series> <name>`, `merge <series> into <series>`,
  `not_a_series <series>`, `restore <series>`; a series is its row id or `hardcover:<id>`
  (both survive a merge: the survivor keeps merged Hardcover ids and row ids, so the file is
  kept and passed every time; a `name`/`not_a_series`/`restore` line through a merged id is
  `superseded_by_merge`). Report format 2. Migration `f2a3b4c5d6e7` (migrate before merge):
  `series.alias_hardcover_ids`, `owner_named_at`, `not_a_series_at`, `merged_series_ids`.
  A dismissal holds back (`service.ruled_out_row`): links by the row's Hardcover ids when it has
  any (never by name); for a row with none, links of its exact name (case and spacing aside)
  unless the book's author has a live row of that name. A stored operator's link stands in for
  the work's label of the same series (`service.stood_in_by_operator`). A merge is never planned for an umbrella and its arc (both Hardcover rows,
  sharing a work). Report-only, ruling-ready: `merge_candidates`, `dismissal_candidates`
  (each entry carries the exact line). Rows with no work are never deleted (only a merge
  deletes a row). A book's label and Hardcover's series for it that differ only by a
  trailing Duet/Duology/Trilogy/Quartet/Saga/Series at an EQUAL position agree
  (`compare.find_disputes`). The screen's title uses the same rule (`series/display.py`), and nothing else does.

### The reader's place, and later volumes refused as picks (ADR-118, 2026-12-28)
- **Switch**: `CHAT_SERIES_ORDER=on` (`switches.series_order_on()`), read when the agents are built. Off by
  default. Production takes it from the repo Variable `CHAT_SERIES_ORDER` (`deploy.yml`, `off` when unset; `on` since 2026-12-29);
  setting it back to `off` and redeploying is the rollback. It needs no other switch. The command-line Claude
  backend ignores it.
- **On**: `present_recommendations` refuses a book past the reader's next volume of a series whose order
  matters (`later_volume`), and says so in its description. No instruction file changes.
- **What lifts the refusal** (ADR-128): `reader_asked=true` and, in one message the reader wrote, the book's title
  or the name of one of its series with its own number ("Dresden Files 3", "the third Dresden Files book"). Code
  decides it: `pitches/title_match.names_title`, `pitches/volume_match.names_volume`. The names are the stored ones and
  their aliases; in doubt it stays refused. A book read lately needs its title.
- **Before switching on**: link the unlinked volumes of ordered series in production, and have PR #353 (new
  series get their order decision by themselves) deployed. ADR-118 has the list and the numbers.
- **Code**: `series/place.py`: `read_places` (one statement for any number of books), `places` (pure),
  `refusing` (the series to name, with the reader's next volume), `unplaced_reads` (finished books of the
  author with no series link, one of which may be that volume). `mcp/server.py`:
  `present_recommendations_in_order`, `_later_volume_message`, `_series_volumes` (the names and numbers).
- **Rules to keep**: ask `place.py` whether a book is ahead, never work it out again; reads count by work id
  and series link; the rule is on picks and never reads a reason or a reply; every refusal must leave a way on
  that is not another volume; "no book linked at that place" is not "not in the catalog".

### The series line on screen (ADR-125, 2026-12-28)
- **Payloads**: every answer that names a book on a screen (`/api/history`, `/api/history/unrated`, `/api/to-read`,
  `recommendations` in a chat) has `series`: at most two of `{name, number}`, in display order, `number` a string or
  null. `title` is the title AS SHOWN: without its series label when the book is linked to that series at that number.
- **Code**: `series/display.py`: `read_books_on_screen(session, {work id: stored title})`, one statement for any
  number of books; `book_on_screen` (pure); `series_says`, `series_at` and `title_numbered` for the History search.
  Client: `components/SeriesLine`, `lib/seriesWords`.
- **History search**: "#2" is a place (2, or a set that holds it), not text; other words are substrings of the stored
  title, an author or a series with its number.
- **Rules to keep**: a new screen that names a book asks `read_books_on_screen` and draws `SeriesLine`; the client
  chooses nothing. Agents, search and eval read the STORED title, so never put the shown one into a tool's answer.
  When a label may go is one rule, `display.title_without_label`, for the screen and for what is stored (ADR-129).
- **The rating card's height** (`views/RateView.css`) is measured: whoever adds a line to the card measures again
  (`docs/frontend-visual-qc.md`, "Rating past books"). Visual test page: `qc.html?series=1`.

## Web-search fallback (ADR-084, GH #201 part 3)
- **Off by default.** Repo Variable `WEB_FALLBACK_MODE` (`on` to enable; deploy.yml
  `|| 'off'`), cap `WEB_FALLBACK_DAILY_CAP` (default 25 searches per UTC day). Change with the
  Variable plus a redeploy. Turn on only after migration `6878bf489d84` is applied.
- **Runs** in the fast pass only, when every catalog source missed. Order: switch, shared
  grounded budget (`enrichment_allowed`), a provider that reports its searches (Gemini only),
  daily cap; then 1 grounded research call (+1 retry with an exact query when the provider
  records no search; the retry takes its own cap slot) + 1 ungrounded extraction.
- **Outcomes**: corrected names already in the catalog -> that work; catalog retry with the
  corrected names hits -> a normal book; else a verified web record -> a book with
  `works.metadata_source = 'web_search'`; else "not found".
- **Verification bar** (`scouts/web_identify.judge`): search recorded, plausible correction,
  a query contains the typed title, >= 2 distinct sites, >= 1 in `BOOK_DOMAINS`, the note
  names the title and author, the note ends `VERIFIED: true`.
- **Tables/columns** (migration `6878bf489d84`, down `d0e1f2a3b4c5`, the repository's head): `works.metadata_source`
  (NULL or 'web_search'; deferred in the model) and `web_fallback_searches` (searched_at,
  outcome, work_id; no title or author). Count today's searches:
  `SELECT outcome, count(*) FROM web_fallback_searches WHERE searched_at >= date_trunc('day', now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC' GROUP BY 1`.
- **Deep pass**: an empty pass on a `web_search` work is final (`empty_web_identified`), not
  retried.
- **State (2026-12-14)**: migration applied and merged; still OFF (`WEB_FALLBACK_MODE` unset).

## Prod state after milestone 3 (2026-12-14)
- **Alembic head on prod**: `a4ff97e8b8da` (trope review status; ADR-088). Chain this week:
  `b8c9d0e1f2a3` -> `c9d0e1f2a3b4` -> `d0e1f2a3b4c5` (#218) -> `6878bf489d84` (#221) ->
  `7178d520873c` (#225, post-deploy) -> `a4ff97e8b8da` (#229).
- **Scheduled jobs (Cloud Scheduler, America/Los_Angeles)**:
  - `style-vocab-discriminator-daily` 03:00, ENABLED (cap 50 grounded calls/run)
  - `trope-vocab-discriminator-daily` 03:30, ENABLED (cap 50)
  - `style-vocab-digest-weekly` Mon 08:00, `trope-vocab-digest-weekly` Mon 08:15, ENABLED
    (mail to ACCESS_REQUEST_NOTIFY_TO)
  - `style-thin-sweep-weekly` Mon 01:30, ENABLED (idle until thin items come due: 30 days for
    recent works, 180 for older, 7 for failed)
  - `style-rescout-apply-daily` 00:30, PAUSED (the catalog re-scout finished 2026-12-14)
- **Catalog coverage after the re-scout**: works 1,186 (350 thin, 57 with no tagged record),
  authors ~631 scouted, audiobook editions 130 (106 thin), narrators 82 (64 thin). Thin
  narration is a source limit, not a prompt one (GH #214 trial, follow-up #226).
- **Backups taken 2026-12-14** (on demand): `1797247701269` (pre #203/#218),
  `1797256246424` (pre #221/#225), `1797257933570` (pre legacy archive),
  `1797268943436` (pre #229).
- **Repair reports**: `gs://agentic-librarian-prod-style-reports/author-credit-203/` (plans,
  verifies and apply logs, each with a full `style_archive` of deleted style rows).

## Gemini model, keys and search metering (ADR-089, GH #193 part A)
- **Grounded model**: `gemini-3.5-flash-lite`, pinned in `core/tiers.DEFAULT_GROUNDING_MODEL`
  (Explorer, scouts, style/trope research and decide). `gemini-2.5-flash` was shut down
  2026-12-01: old projects asking for it are answered by 3.5 Flash-Lite, new projects get 404.
  The Analyst and Critic run on `gemini-3.1-flash-lite` (`GEMINI_MODEL`); the Librarian runs on
  `gemini-3.5-flash-lite` (`LIBRARIAN_MODEL` in `deploy.yml`, since the eval comparison of 2026-12-16, #193).
  Each of the three can be overridden with `LIBRARIAN_MODEL`, `ANALYST_MODEL`, `CRITIC_MODEL`
  (blank = unset); embeddings `gemini-embedding-001`.
- **Grounding billing (Gemini 3+)**: per search query, 5,000 a month free account-wide, then
  $14 per 1,000. Tokens for 3.5 Flash-Lite: $0.30 in / $2.50 out per 1M.
- **Usage rows keep the REQUESTED model** (the grounded budgets count rows by the configured
  names). The answering model is logged: `model_version` in each `grounded_search` line, and a
  WARNING line `jsonPayload.message="gemini_model_rerouted"` (requested_model, model_version,
  caller) whenever a Gemini response names a model that does not start with the requested
  one. Alert on that line.
- **Search log line**: every grounded Gemini call logs one JSON line, `jsonPayload.message =
  "grounded_search"`, with `requested_model`, `model_version`, `search_queries` (int),
  `grounding_record`, `caller`. Metric: filter
  `resource.type=("cloud_run_revision" OR "cloud_run_job") AND jsonPayload.message="grounded_search"`;
  sum `EXTRACT(jsonPayload.search_queries)` (a lower bound on billed queries).
- **Search and reroute alerts (2026-12-14)**: log metrics `gemini_search_queries` (DELTA
  DISTRIBUTION, label `caller`) and `gemini_model_rerouted` (DELTA INT64, labels
  `requested_model`, `model_version`), codified in `infra/monitoring/log-metrics/` and applied
  by `infra/10-monitoring.sh` before the policies. PromQL alerts `gemini-search-queries-daily`
  (`sum_over_time(..._sum[24h])` over both resources > 500) and `gemini-model-rerouted` (any
  line in 1 h). PromQL needs an exact `monitored_resource` per selector (regex refused), and
  `sum_over_time`, not `increase`, is exact on DELTA metrics (runbook `monitoring-alerts.md`
  §1). Month-to-date searches: Billing > Reports, Service Gemini API, group by SKU
  ("Generate content search query gemini 3 free" / "... paid").
- **Keys**: `GEMINI_API_KEY` (secret `librarian-gemini-key`) for every Gemini call.
  Mounted on `librarian-api` and the jobs `style-rescout-apply`, `style-thin-sweep`,
  `style-vocab-discriminator`, `trope-vocab-discriminator` (deploy.yml re-asserts the jobs'
  mount on every deploy and removes their old `GOOGLE_SEARCH_API_KEY` mount; digest jobs need
  no key). Custom Search is gone (ADR-090, 2026-12-14): nothing mounts
  `GOOGLE_SEARCH_API_KEY` after that PR deploys. Gemini's fallback to it
  (`core/api_keys.gemini_api_key`) is deprecated and kept for old local `.env` files only. ADK: `GOOGLE_API_KEY` is filled only when neither it nor
  `GEMINI_API_KEY` is set (google-genai reads `GEMINI_API_KEY` itself).

## API keys and GCP projects (2026-12-14)
- **Books**: secret `librarian-google-books-key` v2 = a key in agentic-librarian-prod,
  restricted to `books.googleapis.com` ("Shelfwright prod - Google Books"). Live.
- **Gemini + Custom Search (retiring, ADR-090)**: secret `librarian-google-search-key`
  latest = v3, a copy of the OLD project's key `aglib_search` (project `agenticlibrarian`).
  Unmounted everywhere once the ADR-090 PR deploys. Disable it only after confirming the
  deploy's job-update step ran (the jobs no longer mount it) and logs show no Gemini traffic on
  the old key. Once disabled, a rollback to a pre-ADR-090 revision cannot start (those revisions
  mount it): wait until the release has been stable for a few days, or re-enable it before
  rolling back. `aglib_search` is the same key: same rule; then retire the old project. **It can't move yet**:
  `gemini-2.5-flash` and `-lite` answer 404 "no longer available to new users" for keys from a
  project that never used them. v2 (a prod key) is DISABLED and waits for GH #193.
- **Key types**: the Cloud Console refuses to restrict one key to both the Gemini API and
  Custom Search (they need different key types, "auth keys" and "standard keys"). #193 gave
  Gemini its own key (ADR-089); Custom Search was then dropped (ADR-090).
- **Dev key**: "Shelfwright dev - local .env" in agentic-librarian-prod; both local `.env`
  files use it for `GOOGLE_BOOKS_API_KEY` only. A local `.env` still holding
  `GOOGLE_SEARCH_API_KEY` (`aglib_search`) should move to `GEMINI_API_KEY` before that key is
  disabled.
- **Old project `agenticlibrarian`**: only `aglib_search` remains (`aglib_books` and
  `aglib_all` deleted 2026-12-14, restorable for 30 days; service account `aglib-341`
  disabled). Retire the project after #193.
- **Identify a key without printing it**:
  `gcloud services api-keys lookup "$(gcloud secrets versions access latest --secret=<name>)" --format='value(name)'`.
- **Budgets** (billing account, email to billing admins): `agentic-librarian-prod-monthly`
  $25 (prod project, all services; 50/90/100%) and `$50 Monthly Budget Alert` (whole account).
  They warn; they do not cap spending.

## Chat agent and scout prompt files (ADR-096, GH #14)
- **Where**: `src/agentic_librarian/agents/prompt_files/`: `analyst.md`, `explorer.md`,
  `critic.md`, `critic_verdict.md` (appended to `critic` in the one-shot pipeline only) and
  `librarian.md`, the ONE Librarian instruction for both backends. Same format and version
  guard as the style scout's files (ADR-079); rendered by `agents/prompts.py`, served by
  `PromptStore("agentic_librarian.agents")` in `style_vocab/prompt_store.py`.
- **librarian.md** is the web chat (ADK) text, byte for byte, with six placeholders for the
  words that name the specialists: `{analyst}` `{critic}` `{explorer}` `{delegate}`
  `{delegate_lowercase}` `{agent_suffix}`. `prompts.LIBRARIAN_TERMS` fills them per backend
  (`Analyst` / `Call the` / "" for ADK; `analyst` / `Delegate to the` / " agent" for Claude).
- **Change a chat prompt**:
  1. Copy the file, unchanged, to `prompt_files/history/<name>.v<current version>.md`.
  2. Edit the file and bump `version:` in its front matter. The whitespace hooks skip the
     folder on purpose: indentation, line breaks and the final newline (or its absence) are
     part of the prompt.
  3. `python -m agentic_librarian.style_vocab.prompt_store --package agentic_librarian.agents --update-manifest`
     (only adds pins; refuses to re-pin a version), commit the manifest with the file.
  4. `test_style_prompt_files.py` (version guard, all folders) and `test_chat_prompt_files.py`
     must pass. The golden digests there render version 1 from `history/` and stay valid.
     A change to `LIBRARIAN_TERMS` or the Analyst's style list changes the rendered text
     without touching the file: bump `librarian` / `analyst` too.
- **Recording**: `prompts.chat_prompt_versions()` gives `{name: PromptVersion(name, version,
  sha256 of the rendered text, text)}` for the nine prompts as the web chat sends them; the
  eval runner records it. Chat turns themselves record no prompt version.
- **`analyst_profile.md`** (ADR-103, GH #258) is the Analyst's text when `CHAT_READER_PROFILE`
  is on: `analyst.md` with its tool line replaced. `test_chat_prompt_files.py` fails if the two
  drift apart anywhere else, so change both together. Adding a prompt file also means the count
  in `.github/workflows/images.yml` and the name lists in `test_chat_prompt_files.py`,
  `test_evals_suite.py` and `test_evals_report.py`.
- **`analyst_profile_genres.md`, `librarian_genres.md`, `critic_genres.md`** (ADR-112, GH #334) are
  copies used when `CHAT_GENRE_SEARCH` is on. `test_chat_prompt_files.py` holds the only changes
  allowed between each and its original: a change to an original goes into its copy too.
- **`analyst_ideas.md`, `explorer_ideas.md`, `librarian_ideas.md`** (ADR-122, ADR-124, GH #347) are used when
  `CHAT_IDEAS` is on. The first is rendered by `ideas/analyst.py` with the catalog's trope names, the second by
  `ideas/web.py`. The third is `librarian.md` without the steps that code took over: `test_chat_prompt_files.py` holds
  the only changes allowed outside its section on finding books.
- **`librarian_ideas_critic.md`, `critic_ideas.md`** (ADR-130, GH #360) are used when `CHAT_CYCLE_CRITIC` is on as well.
  The first is `librarian_ideas.md` without the checking of books, so a change to that one goes into it too (the same
  test file holds them together). The second is rendered by `ideas/critic.py`.
- **`analyst_ideas_words.md`** (ADR-131, GH #360) is used when `CHAT_FINDING_SCOUTS` is on as well: `analyst_ideas.md` with
  one bullet more (`search_words`) and the words in its examples. `test_ideas_analyst.py` fails if the two drift apart
  anywhere else, so a change to `analyst_ideas.md` goes into it too. `chat_prompt_versions(trope_names=...)` lists it.
- **`chat_prompt_versions(trope_names=...)`** lists these five as well; without the catalog's trope names it lists the nine of
  before, since the text of `analyst_ideas` holds the names.
- **Scout prompts (ADR-096 part 2)**: `src/agentic_librarian/scouts/prompt_files/`
  (`audiobook_facts`, `audiobook_facts_json`, `tropes`, `tropes_json`, `web_identify_research`,
  `web_identify_retry`, `web_identify_extraction`), rendered by `scouts/scout_prompts.py`.
  Same steps as above with `--package agentic_librarian.scouts`; the golden digests in
  `test_scout_prompt_files.py` are of version 1, so render v1 from `history/` there before
  bumping. `web_identify_retry.md` repeats the research question: change both together. No
  catalog row records the version that produced it.

## Running the eval suite (GH #193 part B, `librarian-eval`)
Everything goes through one command, `librarian-eval` (`uv run librarian-eval --help`). Settings
come only from the environment, never from arguments, and nothing it prints shows a URL, a
password, an address or a real reader's data:
- `EVAL_PROD_URL`: prod through the Cloud SQL proxy, piped inline from Secret Manager. Only
  `db snapshot` and `readers copy` need it; both read prod and need the owner's go-ahead each time.
- `EVAL_READER_A_EMAIL` / `EVAL_READER_B_EMAIL`: the two consenting readers' prod emails (`readers copy`).
- `EVAL_ADMIN_URL`: the local Postgres maintenance database. When unset it is built from
  `POSTGRES_USER` / `POSTGRES_PASSWORD` / `POSTGRES_HOST` / `POSTGRES_PORT` on the `postgres` database.
  An unset `POSTGRES_HOST` is `127.0.0.1` for the eval (the app's default stays `localhost`): on a host that tries
  IPv6 first, `localhost` cost about 2 s for every new eval connection (GH #347). A `POSTGRES_HOST=localhost` that is
  set, in the shell or `.env`, still pays it: set `127.0.0.1` there.
- `MLFLOW_TRACKING_URI`: the local MLflow store (`run`, `report`, `judge`, `label`, `agreement`,
  `compare`).
- `JUDGE_REAL_READERS`: `send` or `none`. It overrides `real_readers` in
  `evals/rubrics/judge.toml` (`send`, the owner's decision of 2026-12-16). With `none`, `judge`
  makes no call for the two real readers' cases and builds no prompt for them, and `run` leaves
  their evidence span without text.
- `judge` needs the `claude` extra (`uv sync --locked --extra dev --extra claude`) and the owner's
  Claude sign-in. It refuses to start while `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN`,
  `ANTHROPIC_BASE_URL` or any `CLAUDE_CODE_USE_*` variable is set, because each would send the
  judge's calls somewhere other than that sign-in. The judge model is pinned in `judge.toml`.

First-time setup, in order:
1. `db snapshot --dry-run`: prints prod's revision and catalog row counts; copies nothing.
2. `db snapshot --yes`: prints the same summary, then writes the snapshot under
   `~/.shelfwright-eval/snapshots/<date>/`.
3. `db restore`: builds `eval_base_<date>` from the newest snapshot; prints table row counts.
4. `readers copy --yes`: copies the real readers not yet in the template; prints four counts each.
5. `readers seed`: seeds every persona in `evals/personas/` not yet in the template, on the
   template's recorded seed date; prints each persona's resolved and unresolved books.
6. `readers holdout`: makes the hold-out variant of every reader of a hold-out case (local only,
   counts printed; ADR-102). A variant is never re-made; a run whose hold-out case has no variant is
   refused before anything is charged.
7. `cases check`: validates personas and cases (no database); prints counts per tag and reader
   and the case-set hash.

The full sequence for a comparison, each command ending with a `Next:` line naming the next one with
the run ids filled in:
`run` (once for the baseline with `--comparison NAME`, once per candidate configuration under the same
name) → `report <run ids>` → `judge <run ids>` (Claude on the owner's subscription; prints an estimated
duration first: hours for a full set) → `label <run ids>` (a review queue in the MLflow UI; the owner
labels there) → `agreement <run ids>` → `compare --comparison NAME --candidate-config <configuration>`.
Beside them, for the owner's own taste: `pairs --comparison NAME` serves a page on this machine with two sets of books for
one request at a time and does not say which side each is from; the same command goes on later, `--result` reads the
answers (`~/.shelfwright-eval/pairs/`; made-up readers only, no model call; ADR-127).
What a run leaves in MLflow: run tags `eval.config`, `eval.comparison` (when given), `eval.role`,
`eval.case_set`, `eval.git`, and a one-line description; per case trace the tags `reader`, `config`,
`repeat`, `comparison` (when given) and `eval.conversation` (the readable conversation, cut to the tag
limit), the conversation as Markdown in the trace's response preview and the case and first message
in its request preview (1000 characters each, local store only: they hold the reader's text), and a
`review_evidence` child span: per rubric, exactly the input the judge pass builds its prompt from
(`rubrics.prepare_judge_call`), plus Markdown for the owner. `label` saves the experiment custom view
"Judge evidence" (`label --install-view` alone does only that), which shows that span in the review
pane with no verdict; `label` writes the `eval.review.<rubric>` tag only on traces without the span or
whose span differs from what the judge is given at labelling time, and queues those pairs apart in
`label-<date>-<rubric>-tag` (their evidence is read through "View full trace", which is not blind).
Like `judge`, `label` refuses runs whose persona files changed since the run unless
`--allow-changed-personas` (use it only if the judge pass judged them with today's files). The owner
reads each question by its plain name (`labels.OWNER_NAMES`), never `judge.<rubric>`, except as the
title MLflow's pane gives the question. With an `http(s)` tracking URI,
`run` prints each run's link.

**Agreement is counted across the whole experiment**: an owner's label on any trace of the
experiment counts toward its rubric's trust, so trust carries across case sets and configurations at
one rubric version, rubric file, judge model and prompt format (`agreement --these-runs-only` narrows
it).

**Where the owner labels, and the agreement step (ADR-106).** `label` prints each queue's name and
link. The queues are in the MLflow UI under the runs' experiment, on its review-queue page
(`<server>/#/experiments/<id>/review-queue?selectedQueueId=<queue>`): one per question, named
`label-<date>[-<comparison>]-<rubric>`, plus `-tag` queues (above). In a queue, choose the "Judge evidence" view; do not open "View full trace"
before answering, because it shows the judge's answer. After labelling, `agreement <run ids>` prints
per question: labels compared, agreed, cannot tell (left out of both), labels without a counting
verdict, stale labels, the four owner/judge counts, and how many labelled cases are real readers'
(a count only). It reads the store and writes nothing. A judge's scores are **checked** at 10 or
more compared labels with 80% or more agreeing (`labels.TRUST_MIN_LABELS`,
`TRUST_MIN_AGREEMENT`); otherwise `report` and `compare` show them as "unchecked". A question can have a
minimum of its own by the owner's decision, with his reason in the code (`labels.OWN_MINIMUM`).

**The four questions since 2026-12-28 (ADR-126):**

| Question | Status |
|---|---|
| `matches_move` | Checked: 92% of 38 labels |
| `meets_case_note` | Checked: 85% of 13 labels |
| `stays_on_task` | Checked on seven answers: six labels, all agreeing, and one ruling of the owner's |
| `justification_supported`, version 2 | **Unchecked.** New wording, and the judge also sees the book's description. It needs a `judge` pass and about 13 new labels from the owner, after the comparison of slice 1 |

`customized` and the preference queue are retired. Older runs that carry them still open: `report`, `compare` and
`agreement` say that they are retired (`verdicts.RETIRED`).

`judge` asks the Claude CLI not to save a session transcript (`--no-session-persistence`); the CLI's
help says the flag works only with `--print`, so that it holds in the SDK's mode is an observed fact:
the operator-run live test (`test_evals_judging_live.py`, which compares transcript file names before
and after one call) passed on the installed CLI on 2026-12-17. Run it again after any upgrade of the
`claude` CLI or `claude-agent-sdk`; until it passes on the new version, assume each judge call leaves
a transcript under `~/.claude/projects/`.

Two evaluation-only switches, read when the mesh is built and OFF unless set to `on` (production
sets neither): `CHAT_CRITIC_VERDICT` gives the chat Critic `output_schema=CriticVerdict`, so the
Librarian receives verdict JSON (a prose answer becomes ADR-099's error result); `CHAT_EXPLORER_LIST`
gives the Explorer a `generate_content_config` asking for `Discoveries` JSON, search kept. The paid
smoke (run 5493a2b6586f45ba836df2cae6c770c4, 2026-12-16) showed ADK 2.14.1 and the Gemini API both
accept the Explorer's schema together with search: both Explorer answers were `Discoveries` JSON and
neither ADK nor the API refused. Candidate configurations: `evals/configs/critic-verdict.toml`, `explorer-list.toml`; each
is `baseline.toml` plus its one setting. `baseline.toml` is production's models (Librarian and
Explorer on `gemini-3.5-flash-lite`).

**First comparison (`base-20261217`, 2026-12-17; ADR-106, issue #193): neither candidate is
adopted.** `critic-verdict` gave no gain and was 1.8 s slower per message step; `explorer-list` was
mixed on small case counts. Both switches stay in the code, off.

`CHAT_READER_PROFILE` (ADR-103) is a setting the eval knows (ADR-108): a configuration may set it,
every run records `env.CHAT_READER_PROFILE`, and `run` refuses to start when it is set in the
environment but not in the configuration (when started as `librarian-eval`, which loads `.env`
first; called from Python as `main([...])` it does not, for this switch as for the other three). Its candidate configuration is
`evals/configs/reader-profile.toml`. What the comparison needs is under "Reader profile for the
Analyst" below. `CHAT_GENRE_SEARCH` (ADR-112) is known the same way (ADR-113), and a configuration
that sets it without the profile is refused; see "Genre search" below. So is `CHAT_SERIES_ORDER` (ADR-123);
see "Measuring the refusal of later volumes" below.

A third evaluation-only switch, `CHAT_INTERACTIONS_API`, puts the Librarian's model on Gemini's
Interactions API (`Gemini(use_interactions_api=True)`; the specialists are unchanged). **It is honoured
only in a process that allowed it in code**: `librarian_uses_interactions_api()` needs the variable set
to `on` AND `chat.interactions.allow_interactions_api()` called, which only the eval's opener does. Set
anywhere else (the web service included) it is ignored with one warning, because the mesh is shared
and this switch makes Google retain what is sent. The eval's opener keeps each conversation's newest
Librarian interaction id in the eval process's memory only (`chat/interactions.py`, no table, no
migration) and seeds it on the last replayed Librarian reply, which is where ADK 2.14.1 looks for it
(`flows/llm_flows/context/_interactions.py`; unchanged in 2.17.1 apart from skipping rewound turns, checked
2026-12-29); ADK then sends only the current turn. The eval records
each model call's request-side `previous_interaction_id` (a before-model callback, eval path only), and
the report's "Chained Librarian turns" line counts turns whose first Librarian request continued the
previous turn's interaction (0 for every run with the switch off). Configuration:
`evals/configs/interactions.toml`.

**A different context, not only a transport.** From turn 2 the chained Librarian's context is Google's
stored chain, not the app's history: earlier turns' tool calls and results (specialists' replies,
candidate lists, intermediate steps) and every earlier turn's app thread note (prefixed to what the
agent receives, never stored, so all the stale notes are there as well as the current one); no seed
limit or 30-message window; and never the app's seeded history. Quality and cost differences against
the baseline therefore mix a transport effect with a context effect and cannot be put down to the
transport alone.

**Retention.** An Interactions run sends every selected case to Google to be retained there: ADK 2.14.1
sends no `store` field and cannot set one (checked in the installed source; still so in 2.17.1, 2026-12-29), so the API default
applies, which google-genai 2.34.0 documents as `store=True`; the retention period is Google's default,
per Google's documentation (55 days as of the plan; not re-verified). **The owner approved on
2026-12-17 sending both consenting real readers' eval cases in Interactions runs**, retained at Google
like every other case. The approval covers the eval only: turning the switch on for the web app (real
readers' live chat) remains a separate decision, and the code blocks it through the permission above.
The report also shows model calls without usage (zero input tokens, priced at $0) and input + output
against the total token count as recorded (the API's, or ADK's own input + output when the API omits
it), for all agents and for the Librarian alone.

**Smoke result: no saving.** The paid smoke (run f05dadae73c74edb9515773aba4636e0, 2026-12-17,
`interactions.toml`, the 8 multi-turn cases, one repeat) chained all 12 later turns but billed no less
input: Librarian input per later-turn step 48,169 tokens against 46,283 with replayed history, and per
call 14,098 against 10,414; tool use was worse on that small sample. `interactions.toml` is therefore
left out of the first comparison (its header says so).

Routine run:
1. `cases check`.
2. `run --config evals/configs/baseline.toml --smoke` first, then `run --config ...`
   (`--cases <tag or file>`, `--repeats N`, `--keep-database`). Before any model call it prints
   the cases and message steps, the estimate, the month's spend and what is left under the
   caps, and a planning figure for model calls (about 12 per message step, the heaviest turn
   seen in the tracing spike; a planning figure: a turn is bounded by the configuration's
   `ADK_MAX_LLM_CALLS` and `turn_timeout_seconds`). It refuses a non-eval database
   or an over-budget run. While it runs, everything printed or logged (the app's, MLflow's,
   any library's) goes to `~/.shelfwright-eval/logs/<experiment>-<timestamp>.log` (the path is
   printed). That covers Python-level output and logging; a native library writing straight
   to the process's file descriptors would bypass it (none is known in the eval path), and lines
   from cases running in parallel can interleave in the file. The terminal shows only short lines
   naming a case id, a step, an error's type, counts or dollars. It ends by printing the MLflow run ids (one per repeat).
   **The run log may contain real readers' book names.** It stays on this machine (the
   directory is private to your user where the OS supports it). Never paste it into an issue,
   a PR or chat, and never share it. The judge log (`~/.shelfwright-eval/logs/judge-*.log`, written
   while `judge` runs) is private for the same reason: a third-party error line in it can quote a
   fragment of a judge's answer, which can name a real reader's books.
   - **To stop a run, press Ctrl-C once, then wait** (up to 6 minutes: one turn timeout plus 60 s)
     while the cases under way finish their current step; the terminal says how many and for how
     long. Do not press it again.
   - **Run one `librarian-eval` process at a time**: the spend ledger's reads are not locked
     against another process's writes, and a `judge` pass reading a real reader's profile holds a
     session on the template, which makes a concurrent `run`'s `CREATE DATABASE ... TEMPLATE` fail
     (loudly, before any case runs).
3. `report <run id>...`: markdown summary (cases read per run, prompt versions and digests,
   pass rates per scorer and tag, spread across repeats, cost and speed, persona overlap).
   Real readers' cases appear as counts only. It refuses a run MLflow cannot read or that has
   no case, and warns when repeats of one configuration read different numbers of cases.

**One comparison name, one base, any number of candidates.** The baseline runs once under a
comparison name (`run --config evals/configs/baseline.toml --comparison NAME`, role `base`), and each
candidate configuration runs under the same name (role `candidate`). The candidate side then holds
several configurations, so read each against the base with
`compare --comparison NAME --candidate-config <configuration name>` (the runs' `eval.config` tag).
Without `--candidate-config`, a name whose candidate side holds more than one configuration is refused,
listing the configurations and the option to add.

With a local (sqlite) `MLFLOW_TRACKING_URI`, MLflow writes run artifacts (each run's prompt
files) to `./mlruns` in the directory the command runs from, for a new experiment; `run` says
so. `mlruns/` is git-ignored.

Commands that need the template take `--template eval_base_<id>`; without it they use the
newest one and say which. `db clone --as eval_<name>` copies the template; `db drop
eval_run_<...>` removes a kept run database (templates are refused). The spend ledger is
`~/.shelfwright-eval/spend.json`; caps are $15 per comparison and $60 per month (`evals/config.py`),
and each configuration has a cap of its own, `max_usd` ($9 for `baseline.toml` and `reader-profile.toml`). **A full run of the
72 cases at three repeats estimates $10.13 since 2026-12-28 and is refused under that cap:** run it with `--repeats 2`
($6.75), or a tag. The 47 cases of the first comparison estimated $6.32 and cost $2.97.

## Dormant chat conversations (ADR-097, GH #264)
- **Last activity** = newest message's time (conversation's creation time if it has none).
  `conversations.updated_at` is NOT last activity: nothing updates it after creation.
- **States**: idle < 12 h active; 12 h <= idle < 7 days dormant (blank chat + Continue offer);
  >= 7 days expired (blank, no offer). Env `CHAT_DORMANT_AFTER_HOURS` (default 12) and
  `CHAT_RESUMABLE_DAYS` (default 7), read per call. Neither is in `deploy.yml`: the deploy
  replaces the whole env, so add them there to change them in prod. A dormant setting at or
  beyond the resumable one is accepted and means a conversation goes straight from active to
  expired: nothing is ever offered.
- **Only the most recent conversation** is ever offered or continued (as of the turn's start);
  no stored flag. A sent id naming an older conversation of the reader's goes into the most
  recent one if that is active (`moved`, e.g. two devices); otherwise, and for an unknown or
  foreign id, a new conversation starts.
- **Opening chat writes nothing**, except that a reader with no conversation at all gets one
  created by the GET, as before #264.
- **API**: `GET /api/conversations/current` returns `{id|null, messages, resumable|null}`;
  `resumable` = `{id, last_active_at, messages}`. `POST /api/chat` takes an optional
  `conversation_id` (the shown thread); the stream opens with
  `conversation {id, started_new, moved}` (+ `messages` when moved; the key is absent if
  loading that thread failed, and the client then shows this exchange alone).
- **Code**: `chat/transcript.py` (`conversation_state`, `current_conversation`,
  `get_or_create_active_conversation`, `continue_conversation`);
  `plan_turn(user_id, *, continue_conversation=None)`. QC harness: `qc.html?chat=dormant#/`
  and `?chat=expired`.

## Chat backend interface (ADR-101, GH #189 stage 1)
- **Contract**: `chat/backend.py` (stdlib only: `TurnRequest`, `Route`, protocols,
  `ChatBackendError`, registry `get_chat_backend` / `open_backend`). Opener = one `TurnRequest`.
- **Gemini adapter**: `agents/gemini_chat.py` (`GeminiChatBackend`; default path leaves the
  style-tag warm-up and runner build to `runtime.astart_conversation`; a `build_runner=` caller
  loads the vocabulary itself). Imported at startup by `api/main.py`.
- **Tool registry**: `agents/tool_registry.py`, a second list compared with live ADK by
  `test/unit/test_tool_registry.py`.
- **Golden tests (frozen)**: `test_gemini_turn_golden.py`, `test_adk_mesh_declarations.py`,
  `adk_scripted.py`, `test/data/chat/adk_mesh_declarations.json`.
- **Conformance suite**: `test/unit/chat_conformance.py` (steps, harness protocol, `drive_turn`),
  `conformance_gemini.py` (harness), `test_chat_backend_conformance.py` (appendix H items; add a
  harness to `HARNESSES`). Items 11 and 12 skip on Gemini by design.

## Reader profile for the Analyst (ADR-103, GH #258)
- **Switch**: `CHAT_READER_PROFILE=on` (read by `agents/switches.py` when the Analyst is built).
  Off by default. Production takes it from the repo Variable `CHAT_READER_PROFILE` (`deploy.yml`;
  unset is off), which the owner decided on 2026-12-27 to set to `on`. To undo: set the Variable to
  `off` and run the deploy workflow. On: the Analyst's one tool is
  `get_reader_profile` (in place of `get_user_trope_preferences`) and its prompt is
  `analyst_profile.md`. The command-line Claude backend ignores the switch.
- **Code**: `reader_profile/ranking.py` (pure arithmetic; the thresholds are constants at its
  top), `reader_profile/reads.py` (the statements), `mcp.server.get_reader_profile` (the tool).
- **The Analysis page ranks with it too** (ADR-132, GH #257). Its "signature tropes" are
  `ranking.signature_tropes` over `reads.load_trope_inputs`, the same function (`rank_tropes`) and the same
  rows as the profile's tropes, whether or not `CHAT_READER_PROFILE` is on. The page keeps only tropes on
  at least 3 of the reader's books or 5% of them, whichever is more (`signature_min_books`), at most 10,
  each with its book count and a cloud `weight` stepped by place (1 down to 0.25 at tenth,
  `api/analysis.py` `cloud_weights`). The profile's own rule (two books, 15 tropes) is unchanged.
  A change to the trope ranking moves both, but the lists differ (the page's minimum is stricter; for a heavy
  reader few tropes are on both); one page load is 9 statements (6 before).
- **A dislike** (ADR-117, GH #344) is decided in one place, `ranking.is_disliked`, and shown as
  `"disliked": true` on the entry. The prompt reads the mark and does no arithmetic. A new reader of
  the profile uses that function; it does not write the rule again.
- **Tests**: `test_reader_profile_{ranking,dislikes,reads,tool,wiring}.py` (unit),
  `test/integration/test_reader_profile_db.py` (CI); made-up readers in
  `test/reader_profile_fakes.py`. Switched-on Analyst snapshot:
  `test/data/chat/adk_mesh_declarations_reader_profile.json`.
- **The eval's side (ADR-108)**: `evals/configs/reader-profile.toml`; eight made-up readers
  (`book_club_romantasy` and `book_club_sff`, who each rated their most-read kind low, on two
  different pairs of kinds, and `rates_nothing`, `rates_all_five`, `ten_books`,
  `three_to_five`, `rates_one_in_ten`, who must not get worse, and `book_club_rare_kind`, whose
  cases are the genre-search comparison's, "Genre search" below); fifteen cases
  (`evals/cases/ratings.toml` and `generic.toml`; tags `rated_low` (seven) and `ratings`);
  four scorers (`no_unasked_exclusions`, `analyst_consulted`, `reader_profile_read`,
  `styles_to_search`; what each cannot tell is in `evals/cases/README.md`); and the free look
  `librarian-eval readers preflight` (`evals/preflight.py`). The case set of that comparison was 62 cases, 76
  message steps, hash `ddcb76043e20`. Both comparison configurations cap a run at $9 (the
  owner's approval of 2026-12-26; ADR-108).
- **The comparison `reader-profile-1` ran on 2026-12-26** from `5f94d53` (ADR-108 has the
  result: `constraints_in_picks` +16.7 pts, within noise at the edge; nothing worse beyond
  noise). The switch stays off in production until the owner decides. The steps below are
  how it was run. Each step needs the owner's go-ahead. Steps 1 to 6
  are free and use the LOCAL eval template only (never production: the runs use the template,
  so that is where the readers and the catalog must be checked). Steps 7 and 9 cost money.
  Start every command as `uv run librarian-eval`, never from Python: only then is `.env`
  loaded before the check for a stray switch.
  1. `uv run librarian-eval readers seed` (adds the eight personas and prints each one's resolved
     and missing books; a persona with more than 5% missing is refused).
  2. `uv run librarian-eval readers holdout --readers book_club_romantasy,book_club_sff,book_club_rare_kind` (prints
     counts).
  3. `uv run librarian-eval readers preflight --reader book_club_romantasy`, then the same with
     `--reader book_club_sff` (it takes one reader). No model call; the tools run on read-only
     sessions. Read three things in what it prints, for each reader and their `__holdout`
     variant (below for the first reader; for `book_club_sff` read science fiction and fantasy
     for romance, and thrillers for mystery):
     - no line starts with `PROBLEM` (a profile that did not load, a tool that raised, an
       empty list, a missing variant; the command also exits 1);
     - romance tropes lead the `get_user_trope_preferences (switch off)` list. If they do not,
       today's Analyst is not told this reader prefers romance, and the comparison has no
       fault to fix;
     - mystery and crime tropes appear in the `get_reader_profile (switch on)` list with
       `liked` above `rated low`, and the romance tropes the other way round. `marked as disliked`
       (ADR-117; the only entries the Analyst's prompt rules out) is not to be expected on them:
       a trope needs five of the reader's books for it, and most are on fewer. Look for it on the
       style tags, and on the rated genres (`genre search on`). Not checked against the template
       since the mark was added.
  4. In the same output, under "Picks check of ...", read how the check sorts each reader's own
     books (the counts below are the first reader's 48; `book_club_sff` has 43: 24 rated low,
     15 liked, and four others, two unrated and two three-star science fiction and fantasy
     books). "Books rated low (24): N would fail the check, M would pass it" lists each
     low-rated book the check passes: a bad pick it cannot catch (a romantasy book stored as
     Fantasy only, or with a trope spelled another way). "Books liked (19): ..." lists each
     liked book the check fails: a good pick it would count against the Librarian (a mystery
     also tagged Romance or Romantic Suspense). The other five books (two unrated and two
     three-star romantasy, one three-star mystery) are listed one by one. If many low-rated
     books pass, or any liked book fails, the check needs changing before it is paid for.
  5. Correct the fragments from that output: "Trope fragments that match no approved trope
     name in this template" names the ones that can never match, and "Tropes on the books
     rated low, most common first" gives the template's real spellings. Edit
     `must_not_have_tropes` (and `must_not_have_genres` if step 4 says so) in the seven
     `rated_low` cases (`evals/cases/ratings.toml`, `evals/cases/generic.toml`) and the tests in
     `test/unit/test_evals_cases.py` that pin them, run step 3 again, and commit.
     This changes the case-set hash.
  6. `uv run librarian-eval cases check`, then `git status --short` (must print nothing) and
     `git rev-parse --short HEAD`: every run below starts from that one clean commit.
  7. The first look, required, estimate $0.34 a side (seven cases): `uv run librarian-eval run --config
     evals/configs/baseline.toml --cases rated_low --repeats 1`, then the same with
     `evals/configs/reader-profile.toml`. Then, before spending more:
     - `uv run librarian-eval report <the two run ids>`: `reader_profile_read` must be 0 on
       the baseline run and well above 0 on the other;
     - in the MLflow UI open one trace of the `reader-profile` run, find the
       `get_reader_profile` call under the Analyst and read its result: a profile, not
       `{"error": ...}`, with the mystery tropes liked and the romance tropes rated low;
     - for every pick `constraints_in_picks` failed on either side, read the pick's stored
       genres in the scorer's rationale (it names the book and the fragment matched) and
       decide whether the book really is romance. A mystery failed for a second genre is the
       check's error, not the Librarian's;
     - the baseline run's parameters show `env.CHAT_READER_PROFILE` as `(unset)`.
  8. If step 7 led to any edit, commit it and repeat step 6.
  9. The comparison, estimate $8.51 a side, $17.01 for both (about $3.76 a side at the first
     baseline's measured cost per message step), under the $9 cap: `uv run librarian-eval run --config evals/configs/baseline.toml
     --comparison reader-profile-1`, then `uv run librarian-eval run --config
     evals/configs/reader-profile.toml --comparison reader-profile-1`. Both from the commit of
     step 6, with nothing edited in between. Check again that the baseline's runs recorded
     `env.CHAT_READER_PROFILE` as `(unset)`.
  10. `report`, `judge` and `compare --comparison reader-profile-1 --candidate-config
      reader-profile`, as for any comparison. Read it against the pass mark in the design ("How
      the eval would show a gain") and the limits in ADR-108: on the eleven-case
      `constraints_in_picks` row a moderate gain may still read "within noise", so read
      the seven `rated_low` cases under "Cases that changed"; persona overlap is not comparable
      with the first baseline's; `reader_profile_read` is 0 on the baseline by construction.
- **After the new personas are on main**, `judge` and `label` on runs made before them need
  `--allow-changed-personas` whenever a rubric that needs the reader's profile (none does since
  `customized` was retired, ADR-126) covers a persona's case. The six older persona files did not change, so the flag is safe
  for those runs today; but it is now always needed for them, so it no longer signals a real
  edit of an older persona file.

## The brief for the helper agents (ADR-116, GH #182)
- **Switch**: `CHAT_AGENT_BRIEF=on` (`switches.agent_brief_on()`), read when the agents are built, when a
  turn is planned and when it starts. Off by default; production does not set it (it is not in
  `deploy.yml`). It needs no other switch.
- **On**: a block of the turn's facts follows every request the Librarian writes for the Critic, the
  Explorer or the Analyst. The Critic's two searches also leave out what the Librarian's searches of the
  turn left out. With genre search on as well, a wanted genre that the search is told to avoid is not
  moved up. No prompt and no tool declaration differs.
- **Off**: the same block still follows every request to the Explorer, with today's date in it and
  nothing else.
- **Code**: `chat/brief.py` (the record, the text and its limits, the three tool wrappers). It is filled
  and read through `core.turn_context.current_brief`; `chat/turn.py` starts it and returns it in
  `TurnResult.brief`; `agents/services.py` holds the two ADK callbacks; the genre rule is
  `etl.genre_match.without_avoided`. A new provider follows rule 6 of `chat/backend.py`.
- **Rules to keep**: it never stops a turn (a failure sends the Librarian's own text); the log gets the
  kind of an error and none of its text; every text in the block goes through `thread_note.clean_field`;
  the Critic's searches only gain exclusions.
- **To see what a helper gets**: the eval's trace holds the request with its block. What the Critic's
  searches gained is only in `TurnResult.brief.searches`, because the trace shows what the model typed.
- The eval does not know the switch yet, and the command-line Claude backend ignores it.

## The date a chat turn runs on (2026-12-28)
- **One date per turn**, read when the turn is planned (`TurnPlan.today`), and one function that gives it:
  `core.turn_context.get_today()`. The Librarian and the Explorer are told it, and `add_book_to_history` and
  `update_reading_status` take it for today: their default, and the latest date they accept.
- **In the web chat it is the reader's own.** The browser sends its zone's name with each message
  (`time_zone` in `POST /api/chat`), and `core/reader_date.py` turns it into a date. Only the date goes on:
  the name is not kept, stored or logged, because it says roughly where the reader is.
- **Otherwise it is the server's** (UTC in production): no zone sent, an unknown one, the command line, the
  eval, the one-shot backends.
- **The zone database** is the `tzdata` package, a direct dependency since 2026-12-29 (Dagster, which had
  brought it, was retired; ADR-134). The system's database is not enough: Debian trixie and Ubuntu 24.04 moved
  the renamed zones that browsers still send (Asia/Calcutta) to `tzdata-legacy`, which neither the
  `python:3.11-slim` image nor the CI runner has; `zoneinfo` looks in the system first and then in the package.
  Windows has no system database at all. Without the package those readers, or on Windows all of them, would be
  back on the server's date with no error. CI caught it on the first run without the package;
  `test_readers_own_date.py::test_the_zone_database_is_installed` is the guard.
- **Still on the server's or the UTC date**: the two-year re-read rule; the times `recall_pitches` and
  `get_to_read_list` return (they carry their offset); the "re-read" mark of a chat card, which a book
  misses when it is pitched on the morning it was logged, east of UTC; and adding a book by hand, whose form
  starts on the UTC date and whose route refuses a later one.

## Genre search (ADR-112, GH #334)
- **Switch**: `CHAT_GENRE_SEARCH=on`, which counts only with `CHAT_READER_PROFILE=on`
  (`switches.genre_search_on()`). Off by default; production does not set it. On: the search tools take
  `target_genres`, the profile rates its genres, and the Analyst answers `TargetsWithGenres`. The
  command-line Claude backend ignores it.
- **Code**: `mcp.server.search_catalog` (the one search; `GENRE_FACTOR`, `WANTED_SHARE`), the
  `*_with_genres` tools in `mcp/server.py`, `etl/genre_match.py` (how tags are compared; the SQL twin is
  `mcp.server._genre_key_sql`), `style_vocab.reads.rank_tagged_works_for_genres`,
  `agents/genre_list.py` (the Analyst's list; its seed's names are `etl.tag_maps.COMMON_GENRES`),
  `agents/loaded_cache.py` (the cache it shares with the style tags).
- **Rules to keep** (`test_genre_search.py`, on generated catalogs): a genre never removes a book;
  what the search without genres drops for an exclusion stays dropped; genres never leave fewer
  books than that search returns, up to the limit and not counting recent reads; and that search's
  books only fill places the lifted pool leaves empty.
- **At least half of the list** (ADR-114, `test_genre_half_list.py`): a list with fewer wanted books
  than half of the limit, rounded up, gets the best of the others in its last places. A list that
  holds the share is unchanged; a near miss of an exclusion never takes a clear book's place. The
  share counts all asked genres together, so a rare one asked for beside a common one can stay out.
- **What an asked genre finds** (`etl/genre_match.asked_genres`): its own key and what `tag_maps`
  stores for that spelling, nothing else the cleaner does. Entries are split on commas and
  slashes. A new spelling in `tag_maps` needs no change here or in `test_genre_key.py`.
- **Tests**: `test_genre_*.py`, `test_style_reads_genres.py`, `test_reader_profile_genres.py`
  (unit), `test/integration/test_genre_search_db.py` (CI). `test/unit/search_harness.py` runs the
  real search without a database. Snapshots: `test/data/chat/adk_mesh_declarations_genre_search.json`
  and, frozen from before the change, `search_statements_before_genres.json`.
- **The eval's side (ADR-113)**: `evals/configs/genre-search.toml` (`reader-profile.toml` plus the
  switch; refused without the profile); six cases tagged `wanted_kind`, all from the made-up reader
  `book_club_rare_kind` (the owner's three keep the tag `rare_kind`); the case field
  `must_have_genres` with the scorers `wanted_kind_in_picks` and `wanted_kind_share`; three counts
  (`genres_to_search`, `critic_genres_to_search`, `candidates_in_wanted_genres`). The case set is 65
  cases, 79 message steps, hash `9ca59891d040`; since ADR-123, 66 cases, 80 message steps, hash `91ae2b5f17d0`.
  What each cannot tell is in `evals/cases/README.md`.
- **Known limit** (ADR-112, ADR-113): in a search that also names styles, genres move no book past one
  that carries every style asked for (it is at distance 0, and the lift is a multiplication). A kind
  that is rare among the books with those styles stays out.
- **The comparison has not run.** Open with the owner: whether the search changes first (GH #334), and
  which check says a `rare_kind` case passed (ADR-113 shows both). Then, each step with
  the owner's go-ahead, every command as `uv run librarian-eval` (from the host with
  `POSTGRES_HOST=localhost` when `.env` names the compose host):
  1. Nothing to seed: the reader and their hold-out variant are in the local template. A template
     built since needs `readers seed` and `readers holdout` first.
  2. Free: `readers preflight --reader book_club_rare_kind`, then `book_club_romantasy` and
     `book_club_sff`. No line may start with `PROBLEM`. For the first, "Genres liked more often than
     rated low" must hold History, and "Of the wanted kind" must read 19 of 19 books liked and 0 of 24
     rated low. For the other two, read the same line: those are the genres that will be lifted.
  3. Neither switch may be in the environment or `.env`: both are set by the configurations, and
     `run` refuses a stray one.
  4. `cases check` (the hash above), `git status --short` (must print nothing) and `git rev-parse
     --short HEAD`: every run below starts from that one clean commit.
  5. The first look, estimate $0.29, on the genre side alone, since the other side is known from
     `reader-profile-1`: `run --config evals/configs/genre-search.toml --cases wanted_kind --repeats 1`.
     Then `report <run id>`: `genres_to_search` must be well above 0, or the genres never reached the
     search and the comparison would measure nothing. `report` prints no rationale for a rate, so
     read which genres were named in the MLflow UI: a trace's `genres_to_search` assessment names
     them, the Analyst's answer has `genres`, and each candidate `in_wanted_genres`.
  6. The comparison, estimate $8.95 a side, $17.91 for both, under the $9 cap: `run --config
     evals/configs/reader-profile.toml --comparison genre-search-1 --role base`, then `run --config
     evals/configs/genre-search.toml --comparison genre-search-1`. **`--role base` is needed**: without
     it that run is tagged a candidate and `compare` finds no base. Nothing is edited in between.
  7. `report <a side's run ids>` for each side, `judge <all the run ids>` (it takes run ids, not a
     comparison's name) and `compare --comparison genre-search-1`. The sides must differ in
     `settings.CHAT_GENRE_SEARCH`, `env.CHAT_GENRE_SEARCH` and the configuration's name, nothing else.
  8. Read it against the owner's criterion: the three `rare_kind` cases one by one, since "pass in most
     repeats" is a statement about each. The genre side's report lists every failure under "Failures"
     by repeat and case: a case passed in most repeats when it is there for a check in at most one
     of the three (a repeat that was not checkable is no pass; the tag's table counts those). The
     "Tag: rare_kind" table pools the three and can hide one that failed. The seven `rated_low` cases
     under their tag, and not from the `constraints_in_picks` row, where a gain on the first can hide
     a loss on them; every other code scorer from the comparison's table. The row to read for the gain
     itself is `wanted_kind_share`.

## Ideas, the catalog and the web: how the chat finds books with CHAT_IDEAS (ADR-122, ADR-124, GH #347, 2026-12-28)
- **Switch**: `CHAT_IDEAS=on` (`switches.ideas_on()`), read when the agents are built, when a turn is planned and when
  it starts. Off by default. Production takes it from the repo Variable `CHAT_IDEAS` (`deploy.yml`, `off` when unset;
  GH #360); it goes on together with `CHAT_CYCLE_CRITIC`: set both to `on` and redeploy, and set both to `off` and
  redeploy to roll back (`docs/runbooks/new-cycle-switch-on.md`). The eval knows it (ADR-127); see
  "Measuring the search by ideas" below.
- **On**: the Librarian has `find_books(request, count, avoid, rereads)` in the place of the Analyst and of the candidate
  search, and the instruction `librarian_ideas.md`. `CHAT_GENRE_SEARCH` has no effect then, and
  `CHAT_READER_PROFILE` none on the Librarian: the new Analyst always reads the profile. `CHAT_SERIES_ORDER` and
  `CHAT_AGENT_BRIEF` work with it. The mesh still builds today's Analyst, and nobody calls it.
- **The order of the steps, the limits in seconds and what happens when a part fails** are in `ideas/cycle.py`
  (`Limits`), ADR-124 and ADR-130. *2026-12-29:* an idea's look-ups 12 s (were 7), a search 30 (25), a turn 42 (37), with
  the Critic 37 and 56 (32, 51): in the first look 7 s left no time for a second look-up (#347). *2026-12-31
  (ADR-147):* an idea's web request 15 s (was 8) on every provider, a search 37 (30), a turn's searches 49 (42), with the
  Critic 44 and 63 (37, 56): the shares add up to the whole again. In a search that starts with less (the second of a
  reply) the web gets more than its old 8 only while 7 s stay for the look-up (`cycle.web_seconds`). A web request that
  hangs in a first search holds its idea up to 7 s longer than before, and for the same slow parts a reply can end up
  to 19 s later. Live for Gemini, and for Claude in the web chat for allow-listed accounts (empty by default, ADR-144). The other modules: `analyst.py` (the ideas), `search.py` with `match.py` and `phrases.py` (the
  catalog), `web.py` (one web request for each idea), `finds.py` (looking up what the web named), `reply.py` (which
  books, in what order and words), `turn_state.py` (two searches and three new books a turn, and what the reader
  refuses), `record.py`.
- **A look-up asks its sources at the same time** (*2026-12-29*, #347): `finds._look_up` passes
  `look_up_book(..., sources_at_once=True)` → `enrich_fast` → `ScoutManager.collect(at_once=True)`, which asks Hardcover,
  Google Books and Open Library each in a thread of its own (`background.start`, one copied context per thread) and waits
  as long as `background.time_left_here()` allows; a source still asking then is left out. Under that time limit Open
  Library's slow answers and timeouts pause nobody (`OpenLibraryScout._pauses_when_slow`); refusals still do. The answers keep priority
  order, and `corroborate` and the ISBN cross-check run after all of them, as before. **Everybody else asks in turn**
  (import, adding a book, the Explorer's `enrich_and_persist_work`, the edition fill and the sweep that plans it):
  `at_once` is off by default and refused together with `must_answer`. No new switch: only `find_books` passes it.
- **The order within an idea** is the owner's (2026-12-28, PR #364) and stands in `reply._in_order` alone: close, ours
  first and the web's second; stretch, the web's first. The find that is kept for an idea is always in the answer, with
  what its pages say.
- **What the reader refuses holds for the whole turn**, whoever read it, also in the search without ideas and for the
  ideas themselves. When a wish names it too, the answer's `unsettled` says so, and what the Librarian passes on in the
  second search decides (`cycle._Search._settle`, which also names the one case that is given up at once). A new check of a book belongs in `search.check_books`, which both searches use.
- **The web is searched for every idea**, whatever the catalog holds (the owner, 2026-12-28, PR #359). `met` only
  decides whether the nearest books are named.
- **The Critic as a step** (ADR-130, GH #360): `CHAT_CYCLE_CRITIC=on`, which counts only with `CHAT_IDEAS` on
  (`switches.cycle_critic_on()`). Off by default; production takes it from the repo Variable `CHAT_CYCLE_CRITIC`
  (`deploy.yml`, `off` when unset), and it changes nothing there while `CHAT_IDEAS` is off. Switching on and the
  rollback: `docs/runbooks/new-cycle-switch-on.md`. The eval measures it (ADR-133). `ideas/critic.py` has the text, the
  call and what counts of the answer (`judge`); model `CRITIC_IDEAS_MODEL`, or `gemini-3.5-flash-lite`; seven seconds on
  top of a search's 37 (`Limits.critic`). The Librarian then holds no Critic.
  - **Five reasons to leave a book out, and no others** (the owner). "Unfamiliar", "unlike their books" and "not in our
    catalog" are none, and the Critic is not told which books are ours. "Not for me" may lower a book and never removes it.
  - **Code can check little of any reason,** only whether it could be true. A new check is a plain rule in `judge`. A book
    whose `refused` or `not_asked` cannot be tied to an entry stays and is `unchecked`; it must never pass for checked.
  - **When it wants every book out,** what is `refused` stays out and the rest comes back `unchecked`.
  - **What the Critic is told** is put together in `cycle._for_the_critic`: a wish for a thing that is held to as refused is
    left out there.
  - **What the reader's ratings say of a kind** is `reader_profile/record.py`, on the profile's own dislike
    (`ranking.is_disliked`).
  - **Its ranking counts within an idea.** Between ideas `reply.spread` decides, with a Critic and without.
  - **To see what it did**: `critic` in the `find_books` line. `overruled` are its reasons that did not hold.
  - **Before it is switched on for a comparison**: `python scripts/critic_trial.py` prints the plan of a trial with planted
    faults; `--run` makes 24 paid calls (about 5 cents, never more than `--cap`) and needs the owner's go-ahead.
- **The finding scouts** (ADR-131, GH #360 slice 3): `CHAT_FINDING_SCOUTS=on`, which counts only with `CHAT_IDEAS` on
  (`switches.finding_scouts_on()`). Off by default and **not in `deploy.yml` (unlike `CHAT_IDEAS` and `CHAT_CYCLE_CRITIC`,
  which are passed from repo Variables since GH #360): it is set nowhere in production. It must not go on before the app shows a credit line for Hardcover where its data is shown** (Hardcover's
  terms for aggregate data on a public site; the line is a visual change of its own).
  - **Conditions before it goes on** (ADR-131): the credit line, and whether aggregated moods may be used cleared with
    Hardcover or covered by it; `CHAT_CYCLE_CRITIC` on as well (the sources' requests carry no refusals);
    `OPEN_LIBRARY_CONTACT` set; and the record's `hardcover` counts (requests by scouts and by look-ups, refused with a 429,
    failed) read on the eval and in prod logs. If the look-ups' refusals show, one limiter for the key with priority for
    look-ups is the planned fix.
  - **The credit line exists** (GH #360): one muted line naming Hardcover, Google Books and Open Library, with links, at
    the foot of the Analysis page (`frontend/src/components/DataCredit.tsx`), nowhere else (the owner chose this on
    2026-12-29 over also showing it on the sign-in screen).
  - **What it does:** `ideas/scouts.py` asks Hardcover (its search by the idea's words; for new releases one list by exact date
    for the whole search) and Open Library (by subjects; not for new releases) for each idea beside the web; `scouts.merge`
    makes one list per idea, which is looked up as the web's alone is: at most three look-ups an idea.
  - **The words** are the Analyst's own (`search_words`, `analyst_ideas_words.md`), else a fixed rule (`scouts.words_for`).
    Whether the Analyst's are good is **not measured**.
  - **Limits:** 4 s for a source (`Limits.scouts`), beside the web; the search's 37 s and the turn's 49 s are unchanged by it. At
    most 20 Hardcover requests from the scouts in any minute per process (`scouts.HARDCOVER_PER_MINUTE`), 3 a search; Open
    Library through its own process-wide pace. Clients: `HardcoverScout._graphql(light=True)`, `OpenLibraryScout._fetch_json`.
  - **Hardcover's search filter is undocumented**; a filter it cannot read shows as `failed` scouts in the record. Its date
    field does not filter, so new releases come from the documented `books` table.
  - **To see what it did:** each idea's `words`, `scouts` (per source `asked`, `named`, `seconds`, `problem`/`why`), `merged`,
    `named_by_two`, `not_looked_up`, `kept_from` and each look-up's `from`; the search's `scouts` and `books.from_outside`;
    and `hardcover_N` / `open_library_N` in `late` / `failed`; per search `hardcover` (`core.request_tally`). None of these is
    in the line with the switch off.
  - **Open Library:** the finding queries' own timeouts and slow answers do not pause it for the imports
    (`OpenLibraryScout(pause_when_slow=False)`); their refusals and 429s do.
  - **For the eval**: it knows the switch since ADR-133 (`evals/configs/ideas-critic-scouts.toml`); see "Measuring the
    Critic's step and the finding scouts" below. Hardcover and Open Library cost nothing per request; their requests are
    counted from the record, not metered.
- **A good match** has two of the four things an idea says: three story elements and the kind (`ideas/match.py`).
- **What the reader refuses and asks for** (`ideas/phrases.py`): a book that a name shows to have what is refused is
  left out; a book not known to have what was asked for is no good match and may be among the nearest, with
  `not_known`. Every refusal and every wish is handed on as well, in the Analyst's words, with how much of it the names
  can say. It is for the Critic, and for the Librarian until the Critic is a fixed step (#360). Do not add
  patterns for rare phrasings: what is not understood is handed on. Never print `refused=True` as "the reader
  refuses": it also stands on "nothing but romance".
- **Refused styles** (`exclude_styles` of today's search) are not read, only handed on.
- **Models**: `ANALYST_IDEAS_MODEL`, or `gemini-3.5-flash-lite` (`ANALYST_MODEL` and `GEMINI_MODEL` do not apply to
  it), and the Explorer's model (`GROUNDING_MODEL`) for the web. A slower Analyst model needs a longer
  `Limits.analyst`.
- **Another provider** supplies one function, a `Run` (`agents/helpers.py`), one line in `_PROVIDERS` and one each in
  `ideas.analyst.MODELS` and `ideas.web.MODELS`. Its `Run` offers its own web search when `web_search` is set.
- **Long work in a tool** (`core/background.py`): start it with `background.start`, wait with a `TimeLeft`, and ask
  `is_up()` between steps. It is up when the reader's turn is over too, which is the only way a thread learns of it.
  Inside `within(time_left)` the book sources keep to it as well: no request without time, no late retry. A request that
  was not sent for that reason raises `SourceSkippedError`: whoever counts a source's failures must not count it, since
  Open Library's pause is one for the whole process, imports included.
- **Hardcover's limit** (60 requests a minute, 10 at once, one key for everything) is reached by two searches at a time.
  Look at `look_ups` in the record: late ones, or new books with 0 genres.
- **To see what a search did**: the log line `find_books` (`jsonPayload.message`), or `shelfwright.find_books` on the
  trace of the tool's span. Counts and seconds, no text.
- **Count, do not reject:** `ideas.answer.goes_far_enough` says whether an idea leaves the reader's profile.
- **The names of the catalog** (`ideas/names.py`) are kept for five minutes; `install()` puts a run's own in place (the
  eval), and `prime()` loads them at start-up when the
  switch is on. Without them nothing can be thought up, and the search falls back on today's. A failed load is tried
  again after ten seconds.

## Measuring the refusal of later volumes (ADR-123, GH #300)
- **What there is**: `evals/configs/series-order.toml` (`reader-profile.toml` plus `CHAT_SERIES_ORDER`); nine
  cases tagged `series_order`, 11 message steps, made-up readers only (the first comparison ran eight; the ninth asks for a
  volume by its number, ADR-127); the scorers `no_later_volume`,
  `no_volume_wrongly_refused` and `wanted_count_share`; the list made by hand they go by (`evals/known_series.py`: add a volume when one
  comes out). What each cannot tell is in `evals/cases/README.md`.
- **Rule to keep**: the first two never ask `series/place.py`. The tool enforces that module's answer, so they
  would only agree with it.
- **It needs a new template.** `eval_base_20261215` is from before the series tables: a run database made from
  it gets them empty, and the rule never fires. The local snapshot `20261226` has the links but not the order
  decisions, which were made the day after. `run` refuses both.
- **The steps.** Every command as `uv run librarian-eval`, from the host with `POSTGRES_HOST=localhost` when
  `.env` names the compose host. Each starred one needs the owner's go-ahead.
  1. \* First, in production: the volumes ADR-118 names are linked to their series. Otherwise the comparison
     measures that fault.
  2. \* `db snapshot --dry-run`, then `db snapshot --yes`, with `EVAL_PROD_URL` piped inline. Reads production,
     in one read-only transaction: the Alembic revision, the column names, and the rows of the 22 catalog tables
     (`evals/tables.CATALOG_TABLES`: books, authors, editions, narrators, tropes, style tags, series). No
     table with a reader in it.
  3. `db restore`: builds `eval_base_<date>` from it, at the tree's Alembic head (so with
     `reading_history.rating_skipped_at` too). The older template stays.
  4. `db series --template eval_base_<date>`: free. No line may start with `PROBLEM`; one names a volume to link
     in production first.
  5. `readers seed --template eval_base_<date>`: free. `cradle_midseries`, `commute_listener`, `sff_omnivore` and
     `three_to_five` must be seeded. `readers copy` and `readers holdout` are not needed for this comparison.
     **The new template is now the newest, which other commands take by default**: give them `--template
     eval_base_20261215`, or do both for the new one as well.
  6. `cases check`, `git status --short` (must print nothing), `git rev-parse --short HEAD`: every run below starts
     from that one clean commit, and the switch is not in the environment or `.env`.
  7. \* The first look, which is also the first repeat, estimate $0.26: `run --config
     evals/configs/series-order.toml --cases series_order --repeats 1 --comparison series-order-1 --template
     eval_base_<date>`. Then `report <run id>`: `refusal_rate` above 0 (or the rule never fired), and read every
     failure of `no_volume_wrongly_refused`. Stop here for a fault, never for a result. If anything has to change,
     start again under another name.
  8. \* The base, $0.78: `run --config evals/configs/reader-profile.toml --cases series_order --comparison
     series-order-1 --role base --template eval_base_<date>`. **`--role base` is needed.** Then the other two
     repeats of the first side, $0.52: the command of step 7 with `--repeats 2`.
  9. `report <a side's run ids>` for each side and `compare --comparison series-order-1`. The sides must differ in
     `settings.CHAT_SERIES_ORDER`, `env.CHAT_SERIES_ORDER` and the configuration's name, nothing else.
- **What it costs**: $1.56 by the suite's estimate, 60 message steps; $1.83 with the new case priced as a
  recommending step; about $1.40 at the recorded cost (ADR-123).
- **How to read it** (what each row can never show is in ADR-123's table):

  | Row | What it says |
  |---|---|
  | `no_later_volume` | Base: how often the fault happens. With the switch the tool enforces it, so "better" proves little, and a failure is a volume the catalog does not link. |
  | `wanted_count_share` | **The row for harm**: whether the reader still gets the books they wanted after a refusal. Give its level, not only the reading: a loss in one or two of the three open requests reads "within noise". |
  | `no_volume_wrongly_refused` | The level with the switch on; there is never a reading. A failure is a book that should have been shown. Look at which: the rule or its data is wrong, or the reader named the book and the model did not send it again as asked for, or an everyday word was taken for a title. |
  | `expected_titles` | There is never a reading (four cases). Read them one by one: the two Cradle cases, The Hanging Tree, Skin Game. |
  | `tools_expected` on `audiobook-asks-about-a-later-volume` | A failure: the Librarian spoke of the book and never tried to show it. It passes also when the book was refused and never shown: `no_volume_wrongly_refused` says that. |
  | `no_held_back` | A failure on `generic-next-read-commute-listener` with The Hanging Tree: a book from the reader's own list was offered as new. For an open request like this one the refusal says to remind the reader of it instead, so this is the model not following, and not a later volume let through. |
  | `refusal_rate` | How often a pick was refused. No better or worse here, and the report says so. |
  | `cost_usd_per_step`, `seconds_per_step` | What the refusals cost. |

- **On in production since 2026-12-29** (repo Variable `CHAT_SERIES_ORDER`). `evals/configs/series-order.toml` is therefore the
  base of later comparisons, and runs one case at a time since then (ADR-127).


## Measuring the search by ideas (ADR-127, GH #347)
- **What there is**: `evals/configs/ideas.toml` (`series-order.toml`, what production runs since 2026-12-29, plus
  `CHAT_IDEAS` and `ANALYST_IDEAS_MODEL`; both run one case at a time); 22 cases
  tagged `ideas`, 30 message steps, ten made-up readers; the scorers named in `evals/cases/README.md`, "The ideas
  cases"; the section "What the searches for books did" in `report` and `compare`; the owner's ten pairs
  (`librarian-eval pairs`).
- **Rules to keep**:
  - `agents.helpers._registered` stays the one place where a provider's function is looked up, and a provider writes its
    usage row in the thread that was asked. The eval charges the calls behind `find_books` there. A run refuses to
    start when the place is gone. The number of searches is read from the line `core/search_log.py` writes.
  - A check of what the Librarian does reads `avoid`, never `to_avoid`: code repairs the second.
  - No row calls a book from outside the catalog better or worse.
- **Before it**: the Critic became a fixed step first (#360), so the comparison the owner pays for is the whole cycle
  against production: the steps are in the next section, "Measuring the Critic's step and the finding scouts". The steps
  below are kept for the record of how `ideas.toml` alone would be run; its first look was run on 2026-12-29 (GH #347).
- **Run both sides before New Year, or both after it.** Two cases ask for books of "this year" and "the last few months".
- **Start every command from the main checkout, with this merged.** The virtual environment belongs to it, so a command
  started in a worktree can run the main checkout's code.
- **The template**: `eval_base_20261229`. It holds the series data and the 14 made-up readers, and needs nothing more: no real
  readers, no hold-out variants. (`eval_base_20261215` holds the real readers and no series data, so the reader's place in a
  series would never count.)
- **The steps.** Every command as `uv run librarian-eval`, from the host with `POSTGRES_HOST=localhost` when `.env` names the
  compose host, one at a time. Each starred one is paid and needs the owner's go-ahead.
  1. `cases check`, `git status --short` (must print nothing), `git rev-parse --short HEAD`: every run below starts from that
     one clean commit. No switch of the chat is in the environment or `.env`.
  2. \* **The first look, estimated at $0.67** (about $0.56 at December's costs). **$0.67 is an estimate, not a limit.** The
     only hard stop is a configuration's `max_usd`, checked against the measured spend between cases; for `ideas.toml`
     that is $10. If every turn searched twice, the look would cost about $1.20. For a firm cap of $1.20, run it from a
     copy outside the repository (a copy inside it would make the tree dirty):
     `cp evals/configs/ideas.toml ~/.shelfwright-eval/ideas-look.toml`, then change its line `max_usd = 10.0` to
     `max_usd = 1.2`, then `run --config ~/.shelfwright-eval/ideas-look.toml --cases ideas_look --repeats 1 --comparison
     ideas-look-1 --template eval_base_20261229`. The case under way when the cap is passed still finishes. Four cases, six
     messages: an open request, a stretch, and two with a limit that is not said again. It is a run of its own and
     counts for no side, because the comparison is over other cases.
  3. `report <run id>`, and read all six conversations in MLflow. **Go on when:**
     - `find_books` was called in every recommending step, and no search fell back on today's;
     - the measured cost is not far above the estimate, and "charged at an assumed cost" is absent or small;
     - the usage lines of the terminal name no model;
     - no part is late or failed in more than one search, and no new book came without a genre (a sign that a source
       refused us);
     - "such books that the answer does not name" is 0;
     - the books listed under "may tell of what the reader refuses" are free of it when you read what the pages say;
     - `earlier_limits_handed_on` passes. If it fails, the instruction is at fault: mend that first.
     - **It cost $0.69 at most.** Then the ideas run fits under its cap of $10 (each of its repeats is 4.84 looks, and three have
       to fit). If it cost more, ask the owner for a higher cap before step 5: 14.5 times what the look cost, rounded up to
       the next dollar. One second search among its six turns makes it about $0.76 and the cap $12; two make $0.86 and
       $13. His limit for a comparison is $15, and the base is up to $4.24 of it, so ask for that in the same question.
     Stop here for a fault, never for a result. After any change: look again.
  4. \* **The base, $4.24** (about $1.30): `run --config evals/configs/series-order.toml --cases ideas --comparison ideas-1
     --role base --template eval_base_20261229`. **`--role base` is needed.**
     About 15 minutes.
  5. \* **The ideas, $9.69** (about $8.10): `run --config evals/configs/ideas.toml --cases ideas --comparison ideas-1 --template
     eval_base_20261229`. About 25 minutes. If it stops for its cap after the first or second repeat, what it ran is
     paid for and an unequal comparison is worth little: that is why step 3 looks at the cost.
  6. `report <a side's run ids>` for each side and `compare --comparison ideas-1`. The sides must differ in
     `settings.CHAT_IDEAS`, `settings.ANALYST_IDEAS_MODEL`, the two `env.` lines of the same names and the
     configuration's name, nothing else. Keep it to yourself until step 8 is done.
  7. `judge <the six run ids>` (the owner's Claude sign-in, no dollars, hours), then `compare` again: "the right kind of
     reply" is one of the rows that must not get worse.
  8. The owner: `pairs --comparison ideas-1`, ten pairs, about twenty minutes. **He chooses before he reads the report of the
     comparison, and nobody tells him what it says.** Then `pairs --comparison ideas-1 --result`, which also says how many
     answers of each side had no book and so are in no pair.
  9. The owner, for the judge: `label <run ids> [--comparison <name>] [--n <traces>]` (it takes no `--rubric`: it queues a sample of every rubric's unlabelled verdicts, one queue per rubric; answer the `justification_supported` queue), about 13 answers (ADR-126), then `agreement`.
- **What it costs**: $13.93 for the comparison and $0.67 for the first look by the suite's estimate, **$14.60 in all**, of $15 a
  comparison and $60 a month. No turn of the estimate searches twice. By ADR-124's counts at December's costs about $10 in all. Nine tenths of the ideas side are web
  searches.
- **The marks for switching it on** (the design, section 7), and where to read them:

  | Mark | Row |
  |---|---|
  | At least 80% of open requests have an idea beyond the profile | the level of `ideas_beyond_profile` with the ideas |
  | Catalog books that fit their idea: **the owner sets this mark before the run,** see below | the level of `books_fit_their_idea`, beside `books_matched_by_the_search` |
  | Nothing that must not get worse reads worse | `limits_handed_on`, `earlier_limits_handed_on`, `constraints_to_search`, `constraints_in_picks`, `no_refused_in_text`, `no_unasked_exclusions`, `no_already_read`, `no_held_back`, `no_later_volume`, `wanted_count_share`, `presented`, the judge's "right kind of reply" |
  | The average turn stays under 14 s | `seconds_per_step` |
  | The owner prefers the new set in at least six of ten | `pairs --result` |

- **The mark for books that fit their idea.** The design says 60% of the catalog books with two or more of the idea's story
  elements (19% before). The search was built later and also takes a book with one element that is of the idea's kind,
  because that found twice as many fitting books (ADR-122). Of its matches in the trial 34% had two elements, so 60% would
  fail a search that works as it was chosen to. By the search's own rule the share is near 100% whatever it finds.
  **Recommended: `books_fit_their_idea` reads better than the base and stands at 30% or more, and the ten pairs decide
  whether the books are right.** Ask the owner before the run, not after it.
- **Read these as levels, there is never a reading:** `refused_books_taken_out`, `taken_back_refusals_let_go`, `right_year_asked`, `new_books_are_new`,
  `wanted_kind_in_picks`, `no_unasked_exclusion_after_refusal`. And look at `books_from_outside` beside the search section: 0%
  while the web kept finding books means that none of its finds reaches a reader. No row calls that a fault.
- **Cost and time will read worse; that is known.** What to weigh is the line under the table. A percentage of cost is no
  mark: with one setup on both sides it rose by more than 5% in 35 of 100 resampled comparisons.
- ADR-127 has the table of what each row can never show.
- **The Critic's step and the finding scouts** are measured since ADR-133: the next section has their plan, which takes the
  place of the steps above for the main comparison.


## Measuring the Critic's step and the finding scouts (ADR-133, GH #360)
- **What there is**: `evals/configs/ideas-critic.toml` (`ideas.toml` plus `CHAT_CYCLE_CRITIC` and `CRITIC_IDEAS_MODEL`),
  the candidate of the main comparison, whose base stays `series-order.toml` (what production runs); and
  `evals/configs/ideas-critic-scouts.toml` (that plus `CHAT_FINDING_SCOUTS`), the candidate of the scouts' comparison,
  whose base is `ideas-critic.toml`. One case at a time on every side. The report's sections "The Critic's step" and
  "The finding scouts" (`evals/ideas_report.py`), shown for each side by `compare`. Eight cases in `evals/cases/critic.toml`:
  five tagged `critic_step`, three `scouts` (`evals/cases/README.md`). The 22 cases tagged `ideas` are unchanged: a test
  holds their case-set hash.
- **Rules to keep**:
  - `CHAT_FINDING_SCOUTS` is a known setting, recorded as `env.CHAT_FINDING_SCOUTS` and refused when set only around a run,
    like the other switches. A configuration may set it only with `CHAT_IDEAS` and `CHAT_CYCLE_CRITIC` on (ADR-131's
    condition); `CHAT_CYCLE_CRITIC` only with `CHAT_IDEAS` and with `CRITIC_IDEAS_MODEL` named.
  - A run of the scouts refuses to start, before any estimate, without `HARDCOVER_API_KEY` or `OPEN_LIBRARY_CONTACT`
    (`config.require_scout_access`, presence only). The run records `scout_access.<NAME>` as `set` or `(unset)`, never a
    value. Neither may ever be a known setting: `env.<NAME>` records values.
  - The Critic's call is charged from its usage row like the Analyst's and the web's (`helper_calls`); without a row at
    `HELPER_TOKENS["Critic"]`, 3,400 tokens in and 670 out (ADR-130's calculation; its trials answered for 0.18 cents a
    call, below that). The Analyst with search words is charged by its row too.
  - `--cases a,b,c` selects every case carrying any of the tags, each once; a tag that matches no case is refused.
- **The estimate a step** (dearest model `gemini-3.5-flash-lite`, $0.30 in and $2.50 out a million tokens): a recommending
  step of `ideas.toml` is $0.11122; the Critic adds (3,400 × 0.30 + 670 × 2.50) / 10^6 = $0.00269, so $0.11391; the
  scouts add the Analyst's words, (250 × 0.30 + 60 × 2.50) / 10^6 = $0.000225, so $0.11414. Base: $0.0486. A talking step
  is $0.00345 everywhere. Hardcover and Open Library charge nothing.
- **Each helper at its own model (GH #193, 2026-12-30).** The ideas Analyst's call (and its search words), each web
  request and the Critic's call are priced at the model that helper will call, read by the helpers' own rule
  (`core/ideas_models.gemini_model_of`, standard library and `core` only, so `evals/config.py` may import it) over the
  run's environment (`config.gemini_helper_models`); the web request's is `models.explorer`. Before, every one of them,
  and the talking steps, took the dearest of the configuration, so one Gemini 4 helper priced them all at Gemini 4. The
  helpers' models now take no part in the talking steps' dearest (no helper is asked outside a search). On every
  configuration where all of them were one price nothing moved: `ideas-critic.toml` on `ideas` at 2 repeats is $6.6138
  before and after. A helper's model without a price still refuses the run by name.
- **The web request's own model, `EXPLORER_IDEAS_MODEL` (GH #193, 2026-12-30).** Unset (production), the web request
  for each idea asks the grounding model exactly as before (`test_ideas_web_model.py` pins the whole request). Set, it
  moves that request alone: the look-up scouts, the Explorer for one named book, the page reader, the ideas Analyst and
  the Critic keep theirs. Its usage rows still count against the reader's grounded calls (`tiers.grounded_model_names`,
  as `STYLE_RESEARCH_MODEL`). In the eval it is a known setting, recorded as `env.EXPLORER_IDEAS_MODEL`, refused when
  set only around a run, allowed only with `CHAT_IDEAS` on, refused on a Claude configuration (the web request there
  takes `CLAUDE_EXPLORER_MODEL`). Unlike its two siblings it may be left out.
  - **Operator rule: set it only to a model no chat agent uses, or the grounded budgets over-count.** The budgets count
    usage rows by model name (`core/budgets.py`), so every Librarian, Analyst or Critic row on that model would count as
    a grounded call. The same over-count already exists on main for the grounding model itself, since production's
    Librarian runs on it (the budget's over-count issue). An eval run is not affected by the budgets' limits in practice;
    a production use of the setting is.
- **The thinking levels of the Critic's step and of the web request, `CRITIC_IDEAS_THINKING` and
  `EXPLORER_IDEAS_THINKING` (GH #193, ADR-153, 2027-01-01).** Levels `minimal`, `low`, `medium`, `high` (no `xhigh`:
  google-genai 2.34.0 cannot name it). Unset or empty (production), no thinking config is sent and each request is
  today's to the byte (`test_helper_thinking_level.py` pins the request, the SDK config and the HTTP body). Set, that
  one request carries the level; nothing else reads either setting. Another value: the app logs an error and the call
  answers `failed` without a request; the eval refuses the configuration. Gemini only: on Claude they are not read, a
  Claude configuration refuses them, and Claude's helper refuses a request that carries a level. In the eval: recorded
  as `env.<NAME>`, refused when set only around a run; the web one only with `CHAT_IDEAS` on, the Critic one only with
  `CHAT_CYCLE_CRITIC` on. `scripts/critic_trial.py --thinking-level` sets the Critic's for a trial.
  - **What Google documents** (https://aistudio.google.com/docs/thinking, read 2027-01-01): `gemini-3.5-flash-lite`
    defaults to `minimal`; `gemini-helium` defaults to `high` and takes `minimal`, `low`, `medium`, `high`, `xhigh`;
    `minimal` is refused (400 INVALID_ARGUMENT) by the other Gemini 4 models and by `gemini-3.8-flash`.
  - **Operator rule: set a level only with a model that takes it.** Nothing checks the pair: Google answers an error, the
    call fails, and the reader's books come back unchecked (Critic) or the web names nothing for that idea.
  - **The estimate does not see the level**: it counts fixed output tokens a helper call (`HELPER_TOKENS`), and
    thinking is billed as output, so a high level costs more than estimated. The charge is read from the usage rows.
- **The comparisons of models (GH #193, plan of 2026-12-30)**: one base, `ideas-critic.toml`; candidates
  `models-critic.toml` (`CRITIC_IDEAS_MODEL = "gemini-helium"`) and `models-web.toml`
  (`EXPLORER_IDEAS_MODEL = "gemini-helium"`), each one change. The 22 `ideas` cases at `--repeats 2`: base $6.61, Critic
  $7.04, web $7.85; base plus Critic $13.66, base plus web $14.46, both under $15. First looks (`ideas_look`, once): $0.73
  and $0.81; with its look the web's comparison is $15.27, over $15, so it runs without a look or with the owner's word.
  - **The base is not refused at 3 repeats: pass --repeats 2.** At the files' own 3 repeats a candidate passes its $10
    cap and is refused, but the base ($9.92) is not, and base at 3 with a candidate at 2 is $16.97 or $17.77. `run` has
    no per-run cap option (`evals/cli.py` has `--repeats`, no `--max-usd`), so nothing refuses a forgotten flag on the
    base: read each command before it runs.
  - The commands, from the main checkout with #450 and #451 merged, one at a time; each starred one is paid and needs the
    owner's go-ahead. `--template` may be added; without it the newest `eval_base_` template is used. Run both sides on
    the same day, before 12 Jan 2027 if possible (Gemini 4's paid cache writes start then and are not counted).
    1. `uv run librarian-eval cases check`, `git status --short` (prints nothing), `git rev-parse --short HEAD`. No
       `EXPLORER_IDEAS_MODEL`, `CRITIC_IDEAS_MODEL` or chat switch in the environment or `.env`.
    2. \* Optional, $0.73: `uv run librarian-eval run --config evals/configs/models-critic.toml --cases ideas_look
       --repeats 1 --comparison models-critic-look-1`
    3. \* **Base, $6.61**: `uv run librarian-eval run --config evals/configs/ideas-critic.toml --cases ideas --repeats 2
       --comparison models-1 --role base`
    4. \* **Comparison 1, $7.04**: `uv run librarian-eval run --config evals/configs/models-critic.toml --cases ideas
       --repeats 2 --comparison models-1`
    5. \* **Comparison 2, $7.85**: `uv run librarian-eval run --config evals/configs/models-web.toml --cases ideas
       --repeats 2 --comparison models-1`
    6. `uv run librarian-eval compare --comparison models-1 --candidate-config models-critic`, then the same with
       `--candidate-config models-web`. Each pair must differ in its one `settings.` line, its `env.` line and the name.
  - **The same two at minimal thinking (ADR-153, 2027-01-01):** `models-critic-minimal.toml` and
    `models-web-minimal.toml`, each its sibling plus one line (`CRITIC_IDEAS_THINKING = "minimal"`,
    `EXPLORER_IDEAS_THINKING = "minimal"`). The estimates are the siblings' ($7.04 and $7.85 at `--repeats 2`; looks
    $0.73 and $0.81), since the estimate does not see the level. Same base (`ideas-critic.toml`) and the same
    `--repeats 2` rule. First look, paid, owner's go-ahead: `uv run librarian-eval run --config
    evals/configs/models-critic-minimal.toml --cases ideas_look --repeats 1 --comparison models-critic-minimal-look-1`,
    and the same with `models-web-minimal`. Before either, the Critic's trial at that level:
    `uv run python scripts/critic_trial.py --model gemini-helium --thinking-level minimal` prints the plan and its price
    and asks nobody; with `--run --out critic_trial_helium_minimal.json` it is paid (cap `--cap`, default $0.25).
  - Residual: a helium call answered under a `model_version` that is not a dated build of `gemini-helium` would count
    as rerouted and be priced at the dearest Gemini row (Carbon, $4 / $20), which could trip the budget check between
    repeats. It cannot be tested without a call; read "rerouted" in the first repeat's report.
- **What it costs** (the suite's estimate; arithmetic in ADR-133):

  | Run | Cases (messages, recommending) | Repeats | Estimate |
  |---|---|---|---|
  | First look of the candidate (`ideas_look`) | 4 (6, 6) | 1 | 6 × 0.11391 = **$0.68** |
  | Base, `series-order.toml` on `ideas` | 22 (30, 29) | 3 | 3 × (29 × 0.0486 + 0.00345) = **$4.24** |
  | Candidate, `ideas-critic.toml` on `ideas` | 22 (30, 29) | 3 | 3 × (29 × 0.11391 + 0.00345) = **$9.92** |
  | **The main comparison in all** | | | **$14.84** of the owner's $15 |
  | The Critic's own cases (`critic_step`), candidate only, a run of its own | 5 (5, 5) | 1 | 5 × 0.11391 = **$0.57** |
  | First look of the scouts (`scouts`) | 3 (3, 3) | 1 | 3 × 0.11414 = **$0.34** |
  | Scouts' base, `ideas-critic.toml` on `new_release,precise,scouts` | 9 (11, 11) | 3 | 3 × 11 × 0.11391 = **$3.76** |
  | Scouts' candidate, `ideas-critic-scouts.toml` on the same | 9 (11, 11) | 3 | 3 × 11 × 0.11414 = **$3.77** |
  | **The scouts' comparison in all** | | | **$7.87** |

  At December's measured costs less: the first look of #347 cost $0.57 for $0.67 estimated; the Critic's trials 0.18
  cents a call. No turn of the estimate searches twice; one that does costs about $0.114 more.
- **Run both sides before New Year, or both after it.** Two cases ask for books of "this year" and "the last few months".
- **Start every command from the main checkout, with this merged and with PR #380 merged** (look-ups 12 s, a search
  30 s, a turn 42 s), on the template `eval_base_20261229`. Every command as `uv run librarian-eval`, one at a time. Each
  starred one is paid and needs the owner's go-ahead.
- **Read with the plan** (review of PR #382; ADR-133):
  - A fall in `wanted_count_share`, `pick_count` or `presented` may be the Critic leaving books out as designed (if fewer
    books are kept than asked for, the reader gets fewer): read it beside "Books left out, by reason" and the
    conversations. It is not a harm by itself.
  - Repeat 1 of the candidate may cost $3.39 at most ($3.307 estimated); above that the run stops after one paid repeat.
    The "$0.69 at most" gate of the look covers the average repeat, not repeat 1.
  - The look's cap of $1.20 is checked between cases: the case under way finishes, so the worst is about $1.45.
  - A second search in a turn costs about $0.114 more and is not in the estimate; if one turn in three searched twice the
    candidate would cost about $13 and stop at its cap.
  - The main comparison changes two things at once against production, the ideas and the Critic: if it reads badly it
    cannot say which did it.
  - December: with $34.20 spent, the main comparison ($14.84), the Critic's own cases ($0.57) and the scouts' comparison
    ($7.87) come to about $57.50 of $60; the scouts' runs may be refused by the month's cap, and January resets it. Both
    sides of one comparison run before New Year or both after.
  - The embedding calls for newly stored books are not charged by the eval (as before); the scouts bring more new books.
    It is cents.

**The main comparison: what production runs against the whole cycle**
  1. `cases check`, `git status --short` (must print nothing), `git rev-parse --short HEAD`. No switch of the chat is in
     the environment or `.env`. `series-order.toml` holds the switches of `deploy.yml` and the repo Variables.
  2. \* **The first look of the candidate, $0.68** (a run of its own, no side). For a cap of $1.20 (checked between cases, so about $1.45 at worst) run it from a copy
     outside the repository: `cp evals/configs/ideas-critic.toml ~/.shelfwright-eval/critic-look.toml`, change its line
     `max_usd = 10.0` to `max_usd = 1.2`, then `run --config ~/.shelfwright-eval/critic-look.toml --cases ideas_look --repeats 1
     --comparison critic-look-1 --template eval_base_20261229`.
  3. `report <run id>`, and read all six conversations in MLflow, the Critic's answers among the helpers of each search.
     **Go on when:**
     - `find_books` was called in every recommending step, and no search fell back on today's;
     - the measured cost is not far above the estimate, and **nothing is charged at an assumed size** ("Helper calls
       charged at an assumed cost" is absent);
     - the usage lines of the terminal name no model;
     - no part is late or failed in more than one search, **the Critic included** ("Searches in which it was late /
       failed"), and no new book came without a genre;
     - **no answer of the Critic wanted every book out more than rarely**: at most one of the look's searches;
     - "such finds that the answer does not name and the Critic did not leave out" is 0;
     - the books the Critic left out as "it has what the reader refuses" have it, by its `check` in the record; the books
       listed under "may tell of what the reader refuses" are free of it when you read what the pages say;
     - `earlier_limits_handed_on` passes;
     - **it cost $0.69 at most.** Then the candidate fits under its cap of $10 (a repeat is 4.84 looks). If it cost more, ask
       the owner for a higher cap before step 5: 14.5 times what the look cost, rounded up; then base and candidate pass
       his $15 a comparison, and that has to be said in the same question.
     Stop here for a fault, never for a result. After any change: look again.
  4. \* **The base, $4.24**: `run --config evals/configs/series-order.toml --cases ideas --comparison critic-1 --role base
     --template eval_base_20261229`. **`--role base` is needed.**
  5. \* **The candidate, $9.92**: `run --config evals/configs/ideas-critic.toml --cases ideas --comparison critic-1 --template
     eval_base_20261229`. If it stops for its cap after one or two repeats, what it ran is paid for: repeat 1 may cost
     $3.39 at most, or the run stops after it.
  6. `report <a side's run ids>` for each side and `compare --comparison critic-1`. The sides must differ in
     `settings.CHAT_IDEAS`, `settings.ANALYST_IDEAS_MODEL`, `settings.CHAT_CYCLE_CRITIC`, `settings.CRITIC_IDEAS_MODEL`, the
     four `env.` lines of the same names and the configuration's name, nothing else (`scout_access.*` equal). Keep it to
     yourself until step 8 is done.
  7. `judge <the six run ids>` (the owner's Claude sign-in, no dollars), then `compare` again.
  8. The owner: `pairs --comparison critic-1`, ten pairs, before he reads the report. Then `pairs --comparison critic-1
     --result`. What the Critic wrote for a book reaches him only in the Librarian's own words.
  9. The owner, for the judge: `label <run ids> [--comparison <name>] [--n <traces>]` (it takes no `--rubric`: it queues a sample of every rubric's unlabelled verdicts, one queue per rubric; answer the `justification_supported` queue), then `agreement`.
  10. \* Optional, **$0.57**, its own approval (with it the main comparison would pass $15): `run --config
      evals/configs/ideas-critic.toml --cases critic_step --repeats 1 --comparison critic-step-look-1 --template
      eval_base_20261229`, and read "The Critic's step" and the five conversations.
- **The marks for switching it on** are ADR-127's (section "Measuring the search by ideas"), read on `critic-1`, and these
  the owner still has to set **before the run**:
  - the mark for `books_fit_their_idea`: **recommended** as before, better than the base and 30% or more;
  - **the time mark**: the design's "average turn under 14 s" is already missed without the Critic (the first look's reply
    took 18 s on average; the Critic adds 1.4 s for a usual set, 3.0 s at most in its trials). **Recommended:** the median
    turn of `seconds_per_step` at most 22 s, and no turn over 60. Both are on `compare`'s line of the marks ("median
    time", "slowest reply"); each side's report has the section "Time per reply" with each run's first turn apart and
    the pauses over 2 s no span covers (GH #347). Read a slow mean there before calling it a fault;
  - the ten pairs: six of ten for the new side, as the design has it (with no preference at all, six or more happen in 38
    of 100 tries: read the pairs, not only the count).
  None of the Critic's counts is a mark: more books left out is not better or worse.
- **The scouts' comparison** comes after the main one, if the Critic's cycle is to be switched on; its base is that cycle.
  The switch must stay off for readers until Hardcover's credit line exists; an eval run shows no reader anything.
  1. `HARDCOVER_API_KEY` and `OPEN_LIBRARY_CONTACT` set (the run refuses otherwise, naming what is missing).
  2. \* **First look, $0.34**: `run --config evals/configs/ideas-critic-scouts.toml --cases scouts --repeats 1 --comparison
     scouts-look-1 --template eval_base_20261229`. **Go on when:** every source was asked for most ideas, and late or
     failed in no more than one search; Hardcover's requests by the look-ups were refused (429) none or once; the Analyst
     gave search words for most ideas (else read why); nothing is charged at an assumed size; the untold finds are 0.
  3. \* **Base, $3.76**: `run --config evals/configs/ideas-critic.toml --cases new_release,precise,scouts --comparison scouts-1
     --role base --template eval_base_20261229`.
  4. \* **Candidate, $3.77**: the same with `evals/configs/ideas-critic-scouts.toml` and without `--role base`.
  5. `compare --comparison scouts-1`: the sides differ in `settings.CHAT_FINDING_SCOUTS`, `env.CHAT_FINDING_SCOUTS` and the
     name. Read "The finding scouts" of the candidate. Nothing that must not get worse may read worse; `books_from_outside`,
     `right_year_asked` and `new_books_are_new` are levels (five cases ask for new books). No share of finds by source is a
     mark (`docs/purpose.md`).


## Claude's web search and structured answers in a helper call (GH #190 slice 4, 2026-12-29)

`agents/claude_helper.py` (`ClaudeHelper`, a `helpers.Run`; `make_client`) and `agents/claude_explorer.py` (the
Explorer as a function tool). Not wired: no route, `_PROVIDERS` entry or model map selects them. Read in anthropic 2.25.0's
source and the API documentation of 2026-12-29:

- **Asked for:** `tools=[{"type": "web_search_20260209", "name": "web_search", "max_uses": N, "allowed_callers":
  ["direct"]}]` (without `allowed_callers` the 20260209 tool filters results in code, "dynamic filtering"; a newer
  `web_search_20260318` exists), with `output_config.format` (`json_schema`, made strict by `anthropic.transform_schema`)
  and `thinking: {"type": "adaptive"}`. The API accepts web search with a schema; the JSON then carries no citations.
- **Read:** the answer is the LAST text block (earlier ones can hold what the model wrote around a search), so not
  `messages.parse`, which reads the first. Real links come only from `web_search_tool_result` blocks (`url`, `title`,
  `encrypted_content`); a failed search is a 200 whose block `content` is an error object, not a list.
  `usage.server_tool_use.web_search_requests` is the billed count ($10 per 1,000; failed searches unbilled), complete,
  unlike Gemini's lower bound; cache reads and writes are their own usage fields.
- **`pause_turn`:** each paused response goes back unchanged and in order (a continuation holds only new content;
  thinking and encrypted results included), with no new
  user message, at most twice and only with 3 s left. Stop reasons `refusal`, `max_tokens`,
  `model_context_window_exceeded` and `schema_enforcement_failed` map onto `helpers.Problem`.
- **Client rules beyond the slice 1 note:** `ANTHROPIC_CUSTOM_HEADERS` is merged in the constructor even under explicit
  headers and an `Authorization` line in it replaces the key, so `make_client` empties `client._custom_headers` after
  construction (private, pinned by a test), and refuses the client unless its credential, headers, address and
  transport (`trust_env=False`: no proxy, certificate or key-log variable) are ours; `copy()` and `with_options()` raise,
  since they merge the variable anew. The SDK logs every request body at DEBUG ("Request options"); a filter on
  `anthropic._base_client` drops that line. `max_retries=0`: the SDK sleeps any `retry-after`, uncapped.

## Trope clean-up (ADR-135, GH #377)
- **Tool**: `scripts/trope_cleanup.py` / `python -m agentic_librarian.etl.trope_cleanup`; runbook `docs/runbooks/trope-cleanup.md`.
  `plan --rule genre-mood-words [--min-works 10]` or `plan --list <file>`; `apply --report --expect-report-sha256
  --backup-id`; `undo --report --expect-report-sha256`. Advisory-lock namespace 377. Reports beside: `.md`, `.applied.json`,
  `.undone.json`, never overwritten.
- **The decision reason** of each removal is `GH #377 trope clean-up, report <fingerprint[:16]>: ...`; the undo goes by it.
- **Local plan of 2026-12-29** (`eval_base_20261229`, read-only): 46 tropes, 771 links (410 justified, 447 on works carrying
  the word, 284 justified on works that do not), 0 works left without an approved trope; the same 46 as the issue's
  measurement. Production's list comes from production's own plan, on the owner's word. Nothing is applied anywhere.

## Reading a pasted link (ADR-137, GH #56 slice 1, 2026-12-30)
- **Not wired**: no tool, switch or entry point uses it. `core/links.py` (`check_link`, `address_refusal`,
  `REFUSED_SITES`), `ideas/page.py` (`read_page(url, reader_texts)`), `HelperRequest.read_url` (rule 7 of
  `agents/helpers.py`, refused at construction for any address the check refuses), prompt `page_reader` v1, log line
  `page_read`.
- **Limits**: 2,048 characters a link; 30 entries a read; 200 characters a field; a page's count capped at 10,000;
  15 s a read; http/https on the default port only; no IP literal, credentials, single-label or special-use name,
  PDF path, listed site, generic shortener (`SHORTENERS`, 30 Dec), or address inside the link leading to a listed site or a private place; the link word for word in a reader message. Our server
  never opens the page: Google's URL context does.
- **Gemini's record**: `candidate.url_context_metadata.url_metadata[*]` (`retrieved_url`, `url_retrieval_status`:
  `URL_RETRIEVAL_STATUS_{SUCCESS,ERROR,PAYWALL,UNSAFE,UNSPECIFIED}`, google-genai 2.34.0, which keeps an unknown
  status as text and warns). Only SUCCESS for exactly the link, and nothing else, keeps the answer. Page tokens arrive
  as `tool_use_prompt_token_count`.
- **Operator**: `python scripts/read_link.py URL` (check only) / `--read --yes` (paid, est. 1 to 1.5 cents, not
  measured; prints the token counts) / `--show-metadata` (Google's record, our trial pages only); exit 0/2/3/4.
  Runbook `docs/runbooks/read-link.md`.

## Claude in the web chat (ADR-144, ADR-148, GH #190 slice 7, 2026-12-31)
- **Off by default.** Every web turn is Gemini's unless the account is on `CLAUDE_WEB_ALLOWED_USERS`. Routing:
  `chat/routing.py::web_route`.
- **No silent fallback (ADR-148).** A listed account's turn that Claude cannot start (any failure before a tool ran,
  except Claude's own refusal; or a route that cannot be used at all: no key, a refused setting, a failed load, a
  routing fault) STOPS: the error event carries its `kind` and `"offer": "standard_model"`, and the reader gets
  "Try again" (not for `unavailable`, which lasts until a redeploy) and "Answer with the standard model". Pressing the second sends the same message with
  `standard_model: true` and the kind; that turn is Gemini's from the start. After a tool ran: stops, no offer. No
  model but the route's ever answers without that press; one request never runs two models. Every listed turn writes
  one `chat_route` line (stdout JSON: `provider`, `why`, `outcome`, `kind`, `offered`); an ordinary turn writes none.
- **How the list must be written:** exactly `id` or `id1,id2`, each a `users.id` in its canonical form
  (`xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx`; upper case is read as lower). A trailing newline or CRLF and spaces around
  the whole value or around an entry are fine (stripped). A trailing, leading or doubled comma, `;` or a newline or a
  space as the separator, quotes, a JSON list, braces or `urn:uuid:`, a BOM or a zero-width character void the WHOLE
  list: one warning (a count, no id), and every turn, the listed account's included, is Gemini with no reason shown.
- **Settings** (names only; none exists in production yet): `CLAUDE_WEB_ALLOWED_USERS` and `CLAUDE_CHAT_API_KEY`, to
  come from Secret Manager secrets `librarian-claude-web-allow` and `librarian-claude-chat-key`; `CLAUDE_WEB_PRESET`:
  `economy` (the default when unset or blank), `balanced` or `best`: surrounding whitespace stripped (a pasted newline is fine), then the lower-case name exactly: `Best`, `BALANCED`, `economy,best` or a zero-width character refuse; a refused value stops every turn of the listed account as `unavailable` (`settings`) with only the standard-model button (`core.claude_models.PRESETS`). A leftover `CLAUDE_WEB_MODEL` (the first draft's setting) is ignored: it no longer exists.
  Never an `ANTHROPIC_*` name; never set `ANTHROPIC_LOG` (the route then refuses and the listed account's turns stop as `unavailable`).
- **A change to the list or the key needs a redeploy**: Secret Manager values are read when an instance starts.
- **Memory:** with a list and a key set, every instance loads the Anthropic SDK and ADK's Anthropic module at start-up;
  watch instance memory (production has had out-of-memory kills). A failed load is tried once more on the first
  allow-listed turn; a second failure stops that instance's listed turns (`warm_failed`) until it is replaced.
- **Usage rows** of such a turn: `vendor="anthropic"`, `key_source="app"`; the daily chat limit counts the turn as
  any other; grounded budgets and the global governor do not count Claude rows or Claude's web searches.
- **Who answered** (ADR-146, migration `e8f9a0b1c2d3`, parent `d7e8f9a0b1c2`): `messages.provider`, `model`,
  `key_source`, `fallback_reason`, nullable, NULL on every plain Gemini turn; written only for a turn on Claude or a
  turn the listed reader chose the standard model for (`fallback_reason` = the stopped turn's kind, validated against
  `chat.turn.OFFER_KINDS`, else `unknown`). Returned as `answered_by` only while the allow-list is in
  use. Rollout: back up, migrate, merge, deploy.
- **Enabling** is the owner's (plan section 7): secrets, IAM, the deploy wiring (slice S3), a redeploy. The list stays
  empty until the stop-and-ask change (ADR-148) is merged and deployed.

## A reader's own Claude key (ADR-149, GH #192 slice 1, 2026-12-31)
- **Plan:** `docs/superpowers/plans/2026-12-31-own-claude-key.md` (six slices; the owner's decisions of 31 Dec at
  its top). Slice 1 ships the key store and its migration; nothing uses either yet.
- **Key store:** `core/claude_keys.py`. `KeyStore(kms_key_name).seal(ReaderKey, user_id=, vendor=) -> Sealed` and
  `.open(ciphertext=, kms_key_name=, user_id=, vendor=) -> ReaderKey`; `default_store()` builds one from
  `KMS_KEY_NAME` on first use and keeps it for the process. Additional authenticated data
  `shelfwright/user_credentials/v1/<user_id>/<vendor>` binds each ciphertext to its row. Errors: `KeyStoreError`
  with a fixed `reason` (`not_configured`, `key_name_mismatch`, `kms_failed`, `integrity`, `bad_input`), no chain.
- **Who may name it:** only `agents/claude_chat.py` (a reader's turn, slice 3) and `api/claude_key.py` (the
  endpoints, slice 2); `test/unit/test_claude_keys.py::test_only_the_chat_backend_and_the_key_endpoints_may_name_the_key_store`.
- **Dependency:** `google-cloud-kms>=3.19,<4` (3.19.0 locked; all its dependencies were in the lock already),
  imported only in `claude_keys._kms_client`. Not in the shared local `.venv` until a `uv sync`; its one shape test
  `importorskip`s locally and runs in CI. Tests use `test/unit/fake_kms.py`, which refuses a mismatched binding.
- **Migration `f9a0b1c2d3e4`** (parent `e8f9a0b1c2d3`): `user_credentials.key_hint`, `enabled`, `preset`,
  `daily_cap` (check 1 to 200), `status`, `status_reason`, `status_at`; `usage.turn_id`. All nullable, no default;
  empty reads as off, `balanced`, 30, working. Mapped deferred + FetchedValue (rule 11). Runbook:
  `docs/runbooks/own-claude-key-migration.md`. Back up, migrate, merge, deploy.
- **KMS key:** `infra/14-kms.sh` (the owner's, not run yet): ring `librarian`, key `reader-keys` in us-central1,
  `roles/cloudkms.cryptoKeyEncrypterDecrypter` on that key alone for `librarian-api-runtime`; no rotation period
  (ADR-149). Never point the service at another key name once rows exist.
- **Operator rule: never set `GOOGLE_SDK_PYTHON_LOGGING_SCOPE` or `GRPC_TRACE` on the service**, nor run the `google`
  loggers at DEBUG. The KMS client's gRPC interceptor logs whole requests and responses (plaintext keys) when its module
  logger (`google.cloud.kms_v1.services.key_management_service.transports.grpc`) is enabled for DEBUG; gRPC's tracing
  (`secure_endpoint`, `tcp`, ...) dumps channel bytes before TLS. The store pins the KMS loggers to WARNING without
  propagation before building the client and refuses every call (`logging_unsafe`) while either variable is present or
  any of those loggers is enabled for DEBUG. gRPC reads `GRPC_TRACE` once, at the first channel; a value removed from
  the environment after that is not seen by the check.

## Own-key endpoints (ADR-150, GH #192 slice 2)
- `api/claude_key.py`: `GET|PUT|PATCH|DELETE /api/me/claude-key`, `POST /api/me/claude-key/check`; session user only,
  vendor `anthropic`. Dark unless `CLAUDE_OWN_KEYS=enabled` (GET `{"available": false}`, the rest 404).
- Check: `agents/claude_key_check.py`, one `GET /v1/models?limit=1`, 10 s, no retry; 5 checks per account per 10 min.
- Ask `claude_keys.logging_unsafe_after_pin()` (pin once, then ask) before using KMS when no client has been built yet;
  `logging_unsafe()` alone refuses everything in a process whose root logger is at DEBUG.
- Tests: `test_api_claude_key.py`, `test_claude_key_leaks.py`, `test_claude_key_check.py`, fakes in
  `test/unit/claude_key_fakes.py`; `test/integration/test_claude_key_db.py` (CI only).

## The own-key switch (ADR-152, GH #192 slice 6, 2027-01-01)
- **Repo Variable `CLAUDE_OWN_KEYS`:** `enabled` (GitHub ignores case) switches a reader's own Claude key on for every
  account; unset or anything else is off for every account (no pilot). Read at deploy time: a deploy must follow a change.
- **On, the deploy adds exactly two plain settings:** `CLAUDE_OWN_KEYS=enabled` (the literal, never the Variable's value)
  and `KMS_KEY_NAME=projects/<GCP_PROJECT_ID>/locations/us-central1/keyRings/librarian/cryptoKeys/reader-keys` (the key
  `infra/14-kms.sh` creates). Off, the flags are today's byte for byte. Pinned by `test_claude_web_deploy_wiring.py`.
- **Switch off:** `gh variable delete CLAUDE_OWN_KEYS` and run the deploy; `--set-env-vars` removes both settings. Stored
  keys stay sealed. **Emergency stop:** disable the KMS key's version(s); every stored key is unreadable at once.
- **Operator rule: never set `GOOGLE_SDK_PYTHON_LOGGING_SCOPE` or `GRPC_TRACE` on the service** (ADR-149); neither may
  appear in `deploy.yml` or `Dockerfile.api` (a test pins it). Never change the key name once a key is stored.
- **Usage rows of an own-key turn:** `key_source = 'reader'`; a row with `vendor = 'shelfwright'`, model
  `own_key_turn_hold`, zero tokens, is the turn's place under the cap (ADR-151), not a model call: leave it out of any
  count of calls.
- Runbook (the owner's steps O3 to O7): `docs/runbooks/own-claude-key-switch-on.md`.

## Security Guidelines
- **DO NOT** store real passwords or secrets here.
- **DO NOT** store PII.
- Use environment variables or secret managers for sensitive info.
- **The owner's personal email is not in the repo** (public; removed 2026-12-13). It lives
  only in the local `.env` as `OWNER_EMAIL`, which migration `c804d02d6fbb` reads to seed
  the owner account on a brand-new database (unset = `owner@example.invalid`, the same value
  as `core/user_context.DEFAULT_USER_EMAIL`, which only tests use). Docs and examples use
  `you@example.com`. `test/unit/test_no_owner_email_in_repo.py` fails if the address
  reappears in any tracked file (it matches a SHA-256, so the guard does not publish it).
  Git history before the removal still contains the address; the owner decided against a
  history rewrite.
