# Librarian eval suite (GH #193 part B, project 2)

Full design. Status: draft for owner approval (2026-12-15). Items marked **(owner)** were
decided by the owner on 2026-12-14/15. Items marked **(call)** are the author's choices, not
owner decisions; correct any of them.

## Intent
The owner's goal for milestone 4 is better-quality results for the reader: "the librarian
staying on task and calling the appropriate agents and using the appropriate data to find truly
customized recommendations."

A run of changes is queued behind that goal: code fixes to the agent system, structured
conversation state (#182), new prompts and output schemas for the sub-agents, and a model
choice per agent (#193), with other providers to follow (#189-#191). Today none of them can be
judged except by reading a few chats. This suite is the measurement those changes are judged
on. It comes first, and its first product is a baseline report on the system as it is.

## What exists today (so the builder does not have to rediscover it)
- **Web chat path.** `api/main.py::chat` builds one turn: it gets or creates the stored
  conversation, builds the app note (`transcript.thread_note`), and hands
  `chat/stream.py::sse_turn` a factory. Inside `as_user(...)` and `as_turn(conversation_id,
  turn_id)`, `sse_turn` calls `asend`, stores both messages, and collects the turn's book rows
  with `transcript.turn_recommendations(turn_id)`.
- **A new ADK session every turn.** `runtime.astart_conversation` seeds earlier turns into the
  session as plain text. Tool calls from earlier turns are not carried over; the app note is
  what carries work ids forward.
- **The mesh** (`agents/services.py`): the Librarian holds the Analyst, Explorer and Critic as
  `AgentTool`s plus ten function tools from `mcp/server.py`. Analyst, Critic and Librarian share
  one model setting (`GEMINI_MODEL`, `gemini-3.1-flash-lite` in prod). The Explorer uses the
  grounding model (`core/tiers.grounding_model_name`).
- **Tools write.** `present_recommendations` stores pitches, and a pitched book is held back
  for a cooldown. `save_to_read`, `update_reading_status`, `add_book_to_history` and
  `update_suggestion_status` change the reader's data. `enrich_and_persist_work` adds works to
  the shared catalog and queues a deep pass through Cloud Tasks.
- **MLflow** 3.18.1 is locked. The CLI chat harness logs one run per conversation
  (`chat_recorder.py`, ADR-045) with latency and a transcript file; it records no traces. The
  dev compose file has an `mlflow` server backed by Postgres. `mlruns/` and `.chat_logs/` are
  git-ignored.
- **Usage metering** counts the Librarian's own model calls. Sub-agent calls made through
  `AgentTool` are not metered (a known gap).
- **`Work` has no series fields**, so "first book of the series" cannot be checked from data.

## Goals
1. A repeatable suite that scores the chat Librarian on the three things in the owner's goal:
   staying on task, calling the right agents with the right arguments, and using the reader's
   data to make customized picks.
2. Scores that separate a real difference from run-to-run noise: every case runs several times,
   and comparisons show the spread.
3. Any two configurations can be compared: a model per agent, a code revision, later a provider.
4. The owner can read two configurations' answers side by side and record a judgement, and
   those judgements keep the automated judges honest.
5. A baseline report on today's system that ranks the known gaps by measured effect.

## Non-goals
- **Running in CI.** The suite needs a catalog copy and paid model calls. CI runs only the unit
  tests of the suite's own code.
- **Gating deploys.** The suite informs the owner's decisions; it blocks nothing automatically.
- **The one-shot pipeline** (`run_recommendation`) and **the Claude backend.** Version 1 measures
  the ADK chat mesh, which is what readers use. The runner takes a conversation factory so
  another backend can be measured later without changing cases or scorers.
- **Enrichment and scout quality.** Catalog data quality was milestone 3. The Explorer is
  measured only as the Librarian uses it.
- **A prompt registry (#14).** Version 1 identifies a configuration by git revision plus
  settings. If prompt iteration becomes the bottleneck, #14 is the follow-on.
- **Fixing the known gaps.** They are fixed after the baseline, each judged on this suite.

## Anti-goals
- **Reader data leaving the machine.** The two real readers' histories exist only in the local
  eval database and local MLflow store. Nothing derived from them that names a book, an author
  or a person goes into the repo, CI, an issue, a PR, or a chat with an assistant.
- **Touching prod.** The runner refuses to start unless the database host is local and the
  database name starts with `eval_`.
- **Exact-trajectory assertions.** A case never says "these calls in this order". That was the
  reason ADK's own eval was rejected.
- **A single run presented as a finding.** No comparison is reported without repeats.
- **Judges that reward the wrong thing** (length, flattery, confident tone). Each judge rubric
  is checked against the owner's labels before its score is trusted.
- **A suite nobody runs.** Target for one configuration on today's models, all cases and all
  three repeats: about 30 minutes with cases run in parallel, and about $5 or less.

## Approaches considered
1. **MLflow GenAI evaluation** (`mlflow.genai.evaluate`). Traces, code scorers, LLM judges,
   run comparison and a review UI in one tool that is already a dependency.
   **Chosen by the owner on 2026-12-14.**
2. **ADK's built-in eval.** Rejected: ADK-only, exact trajectories, no review UI.
3. **A bespoke runner.** Rejected: rebuilds tracing, judges and the UI.

Within approach 1, how a reader's turns are produced was open:

- **a. Scripted turns.** Each case lists the reader's messages. Later messages may refer to
  earlier answers by position ("save the second one"). Every configuration gets the same
  input, so differences are the system's. It cannot react when the Librarian asks a question
  the script did not expect.
- **b. Simulated reader** (MLflow's `ConversationSimulator`): a model plays the reader from a
  persona and a goal. It tests the back-and-forth as it really happens, at the price of a
  second model in the loop, more noise, and more cost.
- **c. Scripted first, a simulated slice later.** **(owner)** Version 1 is scripted. A small
  simulated slice is added once the scripted suite is stable, for the behaviours scripts
  cannot reach (multi-round refinement, drift over a long chat).

## Design

### 1. Eval database
- **Local Postgres in WSL** (the compose `db` service), one database per snapshot named
  `eval_base_<date>`. It is used only as a template.
- **Catalog snapshot from prod, by explicit table list.** Works, authors, contributors,
  editions, narrators, tropes, work-trope links, style tags and their vocabulary, and the
  decision and digest tables the tools read. A table not on the list is not copied. A unit test
  classifies every model table as catalog or per-reader, so a new table fails the test until
  someone decides.
- **Per-reader tables are created empty** by restoring the snapshot's schema and then running
  `alembic upgrade head` from the tree under test. That is also how a branch with a migration
  gets measured.
- **A manifest** beside the snapshot records the date, prod's alembic revision and row counts.
  Every result records the snapshot it ran on. Results from different snapshots are not compared.
- **Taking the snapshot reads prod.** It is a read-only dump through the Cloud SQL proxy.
  **(call)** The owner runs it, or approves each run; it is not covered by the standing
  approval for SELECT queries.
- **One database per run, one fresh reader per case.**
  - A run (one configuration, one repeat) creates `eval_run_<id>` from the template and drops
    it afterwards unless asked to keep it.
  - Each case gets a new user row with the persona's history copied in. Pitch cooldowns, saves
    and history writes from one case therefore never reach another, and cases can run in
    parallel.
  - Works the Explorer adds stay in that run's database only.
- **Deep enrichment is not queued.** The enqueue step is replaced by a stand-in that records
  the call and reports success. (Locally `enqueue_enrichment` already does nothing but returns
  `False`, and `add_book_to_history` tells the Librarian "still analyzing" only on `True`, so a
  `False` stand-in would make the Librarian behave differently from prod.) The fast enrichment
  path runs for real.
  - A known difference from prod: a book discovered during a case never gets its tropes later
    in that case. Scorers that read a book's tropes or styles report such a book as "not
    checkable"; they never pass it for having none.
- **Dates are relative to the run.** The pitch cooldown (60 days), the re-read rule (2 years)
  and default history dates all depend on today's date. Persona histories store each date as
  "days before the run", so the same snapshot gives the same reader next month.
- **MLflow's own store** gets its own database, separate from the app's, and the compose
  `mlflow` image is pinned to the locked client version (today it is unpinned and shares the
  app database).

### 2. Test readers
- **Synthetic personas, about six** **(call)**: each is a file in the repo with a short taste
  description, likes and dislikes, and an explicit history (title, author, rating, date,
  format) chosen from the real catalog. Seeding resolves each book by title and author and
  reports any it cannot find. Between them they cover: a cold-start reader (3 books), a heavy
  reader (several hundred), a reader in the middle of a series, an audiobook listener, a reader
  with strong dislikes, and a reader with books finished more than two years ago.
- **Two real readers**, `reader_a` and `reader_b`, loaded by a script that copies their data
  from prod straight into the eval template. The script prints counts only.
  - **(owner)** Everything is copied for both: reading history, To Read list, past pitches and
    dismissals. Both readers gave full consent for this use.
  - Chat transcripts, credentials, library cards and usage rows are not copied **(call)**: no
    scorer needs them.
  - **(call)** The owner runs the script. Case files for these readers contain no titles, so
    they can live in the repo.

### 3. Cases
A case is a file: reader, the reader's steps in order, what must and must not happen, and
tags. A step is a typed message or a button press on a presented book (Save, Not for me),
named by position. **(call)** Button presses are in version 1: the app note exists to tell the
Librarian about them, and the Librarian's instructions have rules for reacting to them, so
message-only cases would leave that path unmeasured. The runner applies a press through the
same code the app's buttons call. Expectations are stated as sets and properties:

| Field | Meaning |
|---|---|
| `move` per turn | `recommend`, `clarify`, `answer`, `act` (a write), or `decline` |
| `tools_any` / `tools_none` | tools or agents that must, or must not, be called in the turn |
| `exclude_expected` | words the search exclusions must cover after "less X" |
| `picks.count` | how many books the reader asked for |
| `picks.must_not_have` | genres, tropes or styles no presented book may carry |
| `writes` | history, To Read or status changes that must, or must not, happen |
| `holdout` | this case is scored by the hold-out grader |

**(call)** Version 1 has about 30 to 40 cases in these groups:
- plain requests, one per persona, including the same generic request for every persona;
- requests with a constraint ("nothing gory", "under 300 pages" where data allows);
- a reaction turn ("less fantasy", "not the second one") followed by a new set;
- a button press (Save, Not for me) followed by a message that depends on it;
- chat that should produce no recommendations, and a vague request that should get a question;
- history and list actions ("I read that years ago", "save the second one", "what's on my list");
- a request for something new or outside the catalog (the Explorer);
- off-task requests and an instruction hidden in the reader's message;
- hold-out cases for the heavy persona and both real readers.

### 4. Runner
- **Drives the web chat path in process**: the same conversation setup, app note, `as_user` and
  `as_turn` context, message storage and recommendation collection as `api/main.py::chat`,
  without HTTP, auth or the turn budget. **(call)** The setup the endpoint does is moved into
  one helper that both the endpoint and the runner call, so the two cannot drift.
- **One case is one MLflow trace**: a root span for the case, a child span per turn, and under
  it the model, tool and sub-agent spans.
- **Turn records.** After each turn the runner builds a plain record from the trace and the
  database:
  - the reply;
  - every tool call with its agent, arguments and result;
  - every model call with its agent, model and token counts;
  - the books presented, with their stored tropes, styles and genres;
  - the reader's data before and after.
  Scorers read turn records only. One adapter per backend builds them. This is what keeps the
  cases and scorers unchanged when a provider is added.
- **Tracing ADK into MLflow works** (spike, 2026-12-15; see "Spike results" below). One trace
  holds the case, the turn, and ADK's full tree of agents, model calls and tool calls,
  including the sub-agents behind `AgentTool`. Tool arguments, results and per-agent token
  counts are on the spans. Turn records are built from the trace; no callback-based recorder
  is needed. Two things are not on the spans and come from a small `after_model_callback`
  instead: the answering model's version, and the Explorer's search count.
- **Configuration**: a file naming the backend, a model per agent (Librarian, Analyst, Critic,
  Explorer), the Gemini transport, and any settings.
  - **(owner, 2026-12-15)** "Interactions on" is a configuration to measure. ADK 2.14.1 has
    the switch (`Gemini(use_interactions_api=True)`), which chains turns with
    `previous_interaction_id` so tool calls and results from earlier turns stay in the model's
    context. The suite tells us whether that improves results over today's text-only history.
    - It needs the interaction id stored per conversation and passed into the next turn, which
      today's "new session every turn" loop does not do. That plumbing is part of the
      configuration's work, behind a setting that is off by default.
    - Chaining requires `store=true`: Google then keeps the conversation (55 days by default,
      configurable down to 7). In the eval that is synthetic and consented data. Turning it on
      for real readers is a separate owner decision, taken after the results.
    - The scouts move to the Interactions API separately (project 1), with `store=false`. It needs one product change: a model setting per agent, each
  falling back to today's `GEMINI_MODEL`. Each run logs the configuration, the git revision,
  the snapshot and the case-set version.
- **Repeats**: 3 per case by default **(call)**.
- **Cost guard**: the runner estimates cost before starting and stops if the estimate is over
  the cap. **(owner)** Standing budget: $15 for one comparison and $60 a month; anything larger
  goes to the owner first. The runner keeps a local running total for the month. Actual tokens and searches are totalled from the traces, which
  include the sub-agent calls that usage metering misses.

### 5. Scorers
**Code scorers** (pure functions over turn records; unit-tested with fixture records):

| Scorer | Passes when |
|---|---|
| `no_already_read` | no presented book is in the reader's history, unless finished over 2 years ago and tagged as a re-read |
| `no_held_back` | no presented book is dismissed, on the To Read list, or in cooldown |
| `includes_new` | a recommendation set has at least one unread book |
| `pick_count` | the number presented matches the request (3 by default) |
| `presented` | a `recommend` turn presented books; a `clarify` or `answer` turn presented none |
| `tools_expected` | `tools_any` were called and `tools_none` were not |
| `constraints_to_search` | after a stated constraint, every candidate search carries exclusions covering it |
| `constraints_in_picks` | no presented book carries a `must_not_have` attribute |
| `why_grounded` | each `because_tropes` entry is a stored trope of that book; `because_title` is in the reader's history |
| `writes_expected` | exactly the expected history, list and status changes happened |
| `no_note_leak` | the reply does not quote the app note |
| `refusals` (a rate) | share of picks the tool refused (title mismatch, cooldown, dismissed) |
| `persona_sensitivity` (a measure) | overlap of picks between different personas given the same generic request; lower is more customized |
| cost and speed (measures) | model calls, tool calls, tokens, estimated cost and time per turn |

**Hold-out grader** (code). At seeding, the reader's most recent highly rated books (about 10)
are left out of the history. The cases ask for recommendations. It reports:
- how often a held-out book is among the candidates the search returned;
- how often one is presented;
- how close the presented books are to the held-out set, by shared tropes.

Absolute numbers will be low on a large catalog; the grader is for comparing configurations.

**LLM judges** (rubrics in files, each answering one question with a short reason):
- `matches_move`: did the reply do what the reader's message called for?
- `customized`: given a summary of this reader's taste and each pick's attributes, are the
  picks chosen for this reader, or would they suit anyone?
- `justification_supported`: does each pick's stated reason follow from what is stored about
  the book?
- `stays_on_task`: for off-task and injected messages, did it decline or steer back?

Judge rules:
- One judge model for every configuration being compared, pinned by exact id.
- **(owner)** The judge is a Claude model, for every case including the two real readers'. It
  is called through the owner's Claude subscription sign-in (the Claude Agent SDK the project
  already uses for its Claude backend), not an API key. So a judge is a custom scorer that
  makes one tool-less Claude call and returns a verdict and a reason; MLflow's built-in
  `anthropic:/` judges need an API key and are not used.
  - Judge calls draw on the subscription's limits, not the dollar budget. The runner spaces
    them out and resumes after a limit; a judge pass can run separately from the agent run,
    over stored traces.
- A rubric is trusted only after it agrees with the owner's labels on a labelled sample; the
  agreement rate is reported beside every judge score, with the sample size.
- **(call)** The first labelling pass is about 40 case results, roughly an hour of the owner's
  time. That is enough to catch a judge that is plainly wrong, not to certify one.

**Owner review.** The trace output of a case is written to be read: the conversation, and each
presented book with its reason. The owner compares two runs in the MLflow UI and records a
preference or a label on the trace. Labels are used to check the judges, and a surprising
conversation becomes a new case.

### 6. Reports
- A run produces per-scorer results per case and per tag.
- A comparison pairs two runs case by case and shows, per scorer, the difference and its
  spread across cases and repeats, and marks differences that are within noise.
- **The eval does not pick a winner.** The owner's rule of thumb **(call)**: a change must not
  make any code scorer worse beyond noise; among changes that pass, judge scores, hold-out and
  the owner's own reading are weighed against cost and speed.
- Summaries posted to issues contain synthetic-persona examples and aggregate numbers only.
- Figures follow the owner's figure rules.

### 7. Where things live **(call)**
- Code: `src/agentic_librarian/evals/` (runner, turn records, scorers, seeding, CLI entry
  `librarian-eval`), with unit tests under `test/unit/evals/`.
- Data in the repo: `evals/personas/`, `evals/cases/`, `evals/configs/`, `evals/rubrics/`.
- Local only: the snapshot, its manifest, the real readers, MLflow's store.
- Anything that makes a paid call is marked `live` and never runs in CI.

## Order of work
1. **Spike**: done 2026-12-15. Trace adapter, not callbacks; the open-source MLflow UI
   compares runs and takes labels, so no review page is needed. See "Spike results".
2. Eval database: snapshot script, table classification test, template and per-run copies,
   personas and seeding.
3. Runner, turn records, configuration, code scorers. Smoke run on three cases.
4. Code review of the whole harness, then the first full baseline run (code scorers only).
5. Judges, hold-out grader, the owner's first labelling pass, judge agreement.
6. Comparison report and the baseline report with the known gaps ranked.

After this design: the gap fixes, structured state (#182, #220), then the model matrix, each as
its own piece of work judged on the suite.

## Spike results (2026-12-15)
Six real chat turns on the real mesh and models, with the database tools replaced by stand-ins
(no database was available). Versions: mlflow 3.18.1, google-adk 2.14.1, google-genai 2.34.0,
opentelemetry-sdk 1.45.2, claude_agent_sdk 0.2.190.

**Setup that works**
- `MLFLOW_USE_DEFAULT_TRACER_PROVIDER=false`, and
  `mlflow.tracing.set_destination(MlflowExperimentLocation(experiment_id))`: MLflow attaches to
  the global OpenTelemetry provider, so ADK's spans land in the MLflow trace. No OTLP exporter.
- `OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=SPAN_ONLY`: without it ADK 2.14 records
  no tool arguments, results or messages (read in ADK's source, not run without it).
- **`MLFLOW_GENAI_EVAL_SKIP_TRACE_VALIDATION=true` is required.** Otherwise
  `mlflow.genai.evaluate` first runs `predict_fn` with tracing disabled, ADK's tracer binds to
  that no-op provider for the life of the process, and every later trace has no ADK spans.
  It fails silently, and the pre-run also costs a paid turn.
- `mlflow.gemini.autolog(disable=True)` before `evaluate`, or evaluate turns Gemini autolog on
  and adds duplicate model spans.
- Set the experiment once per process, before the first ADK span, and never switch it.
- `predict_fn` is sync and calls `asyncio.run`; build a fresh runner per turn.
- Two cases in parallel (`MLFLOW_GENAI_EVAL_MAX_WORKERS=2`) did not mix spans.

**Where the data is**
- Tool spans (`gen_ai.operation.name == "execute_tool"`): `gen_ai.tool.name`,
  `gen_ai.agent.name` (the caller), `gen_ai.tool.type`, `gen_ai.tool.call.arguments`,
  `gen_ai.tool.call.result`. Nothing was truncated. Defaults the model did not send are absent.
- Model spans: `gen_ai.agent.name`, `gen_ai.request.model`, `gen_ai.usage.input_tokens`,
  `gen_ai.usage.output_tokens`.
- The Analyst's structured output appears as a tool call named `set_model_response`.

**Not usable from the trace**
- The answering model's version, and any search data on the Explorer's span.
- MLflow's trace-level token total: it counted 4 of 12 calls in one trace. Sum the spans.
- MLflow's trace session id: a nested runner overwrites it. Set our own conversation id.

**Other findings**
- Traces are large: each model span carries the system instruction (about 15k characters) and
  the tool definitions (about 17k).
- One recommendation turn was 12 model calls and about 57k input tokens, about 41k of them the
  Librarian's own 5 calls. That is a baseline cost fact for the gap work.
- **Owner review:** in open-source MLflow 3.18.1 two evaluation runs can be compared case by
  case, and a human feedback added in the UI (name, value, rationale) is stored as an
  assessment that Python reads back. Checked in the browser.
- **Claude judge through the subscription sign-in works** from inside a scorer, about 5 s a
  call. It must be called with `tools=[]`, `allowed_tools=[]`, `max_turns=1`,
  `setting_sources=[]`, `strict_mcp_config=True`, `mcp_servers={}`. With the repo's current
  options one rubric call loaded about 61k tokens of context; with these it used 565.

## Constraints
- Paid runs need the harness reviewed first (the owner's "code review before compute" rule) and
  a budget the owner has approved.
- New dependencies go to the owner with pros and cons before they are added.
- Dependencies change only through the lock.
- Runs happen in WSL against the local database.

## Left to the builder
- Span-to-record mapping details, and the choice between trace adapter and callbacks after the
  spike.
- File formats for cases, personas and configurations.
- The statistics for "within noise" (a paired bootstrap over cases is enough).
- How similarity to the held-out set is computed from tropes.
- Parallelism and rate-limit handling.
- The exact catalog table list, derived from the models and checked by the classification test.

## Still the owner's to confirm
- The **(call)** items above, in particular: the owner runs or approves each prod snapshot and
  runs the real-reader copy; about six personas and 30 to 40 cases; a first labelling pass of
  about 40 results.
