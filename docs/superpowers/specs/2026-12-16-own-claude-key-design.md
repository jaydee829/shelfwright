# A reader's own Claude key for the chat agents (GH #192, with #189 and #190)

Full design. Status: the owner answered all eight questions and all seven approaches on
2026-12-16 (next section). One item stays open: which loop runs the sub-agents (approach 2, decided by a short
spike). The probe for search with enforced JSON ran on 2026-12-16: they combine (approach
3, "The probe: result"). It covers the provider-neutral
chat backend (#189), Claude as a backend (#190) and the reader's own key (#192), because the
last one cannot be planned without the first two. Each stage gets its own implementation plan
later.

How to read the marks:
- **(owner)**: decided by the owner on 2026-12-15 (issues #189 and #192) or on 2026-12-16
  (the section "Owner's decisions").
- **(call)**: the author's choice, not an owner decision. Correct any of them.
- **(lead)**: ruled by the lead engineer on 2026-12-16 after a builder's check (appendix
  J). Open to the owner's correction.
- **[V: source]**: checked on 2026-12-15 or 16, in the code at `origin/main` (07345a7), on a
  named branch, or on a named documentation page. Appendix F lists the pages.
- **[I]**: the author's inference. Nothing was run to check it.

Reading guide: the questions, then "Intent" to "Staged delivery", are the fifteen-minute
read. The sections after that and the appendices are reference for whoever plans a stage.

Sources: the Claude platform documentation tools and context7 were available and were used
for every statement about the Anthropic API and SDK. Nothing about them is written from
memory. Appendix G lists what the pages did not settle. No model call, paid call or
production access was made for this document.

## Owner's decisions, 2026-12-16

The questions and approaches below are kept as written, so the reasoning stays readable.
Where this section and a later one differ, this section is the decision.

Questions:
1. **A key rejected on this very turn: (a).** Answer on the standard model with a notice,
   only within the reader's free turns for the day.
   *Note, 31 Dec 2026: replaced for the web chat by ADR-148. The owner: "190 web: a failed first call stops and asks
   including your advice to stop mid-turn." A failure before any tool now stops the turn and offers "Try again" and
   "Answer with the standard model"; no other model answers until the reader presses the second, which sends the
   message again as a turn of its own. A failure after a tool still stops, with no offer. Where sections 5, appendix C
   and appendix J describe an automatic fallback with a notice, the web chat follows ADR-148.*
2. **Lift the key store out of #157 now: yes,** with `google-cloud-kms` (approach 4a).
3. **Spend protection: yes.** A daily cap in turns, default 30, which the reader can change
   on the settings screen, and the fixed ceilings inside a turn.
4. **Three presets: yes,** with an info tooltip on the settings screen that says what each
   preset means (which model runs which agent, and the rough cost).
5. **A switch takes effect on the next message.**
6. **Comparison in stages:** Balanced first. Best (Opus 5.5) only after the owner's separate
   approval. The first run's measured cost is checked against what Anthropic's console
   reports for the key before anything larger runs (approach 6, "Checking our cost figure").
7. **Search sources are not shown to the reader at first.**
8. **No question to Anthropic before other readers use their keys.** The owner accepts the
   risk: other apps take their users' API keys, and if Anthropic objects the feature is
   withdrawn. This removes the gate from stage 5. The risk stays in "Residual risks".

Approaches:
1. **b,** the explicit contract. A typed event stream (option c) is of interest later, for
   streaming the reply as it is written; nothing in b blocks it.
2. **a for now, and the owner asked for a closer look at b.** The comparison is in approach
   2. It ends in a short spike at the start of stage 2 that decides between them.
3. **Anthropic's web search.** It is billed to the reader's key (approach 3, "Who pays for
   search"). Whether search and enforced JSON combine is settled by a probe (approach 3,
   "The probe"). The Critic's output is covered there too.
4. **a,** the parked store's design, lifted out now.
5. **Agreed, with one rule added: a key is never deleted except by the reader pressing
   Remove.** Switching Claude off, running out of credit, hitting a spend limit or the daily
   cap all leave the stored key in place.
6. **Agreed as written.** Reading Anthropic's own usage figures was considered and is not
   part of this design (approach 6, "Anthropic's usage figures").
7. **One usage row per model call.**

Settings screen: the sketch is sufficient. The on/off control is a toggle switch, not a
button. A clickable mock-up is being built for review.

## Questions for the owner

Most important first. Each has a recommended answer, so "yes" is enough for most.

1. **A reader's key stops working. What does the reader get?**
   Two cases are settled **(lead)**. A key already marked "not working" counts as no key:
   the reader is an ordinary free reader, with the free daily limit. A turn that fails
   part-way (Anthropic overloaded, rate limited, network) stops with a message and is never
   re-run on the other provider, because its tools may already have stored pitches.
   The open case is a key rejected on this very turn (invalid, expired, no credit, their
   spend limit), after the reply has begun to stream:
   - **(a)** Answer on Shelfwright's standard model, with a notice and a link to Settings,
     only if the reader still has free turns today. That turn counts against their free
     limit. Otherwise end the turn with a message pointing to Settings, the same position
     as any reader at their daily limit. Shelfwright pays, within the free allowance.
   - **(b)** Always answer on the standard model, up to a small separate allowance (say
     five a day). Shelfwright pays, beyond the free allowance.

   Recommended: (a). The parked Gemini key work (#157) chose "never fall back" to protect
   Shelfwright's bill; (a) spends nothing beyond the free tier.
2. **Take the key store out of the parked #157 now, without waiting for the monetization
   work?**
   Recommended: yes, as a fresh small PR that reuses its design and about four of its
   files. #157 itself is five months old and stacked on the payments work. This adds a
   second new dependency, `google-cloud-kms`, which #157 had already chosen. To add none,
   the same KMS can be called over REST with a library already installed.
3. **Spend protection on the reader's key: a daily cap counted in turns, default 30 a day,
   and fixed ceilings inside a turn. Agreed?**
   Recommended: yes. 30 turns is about $2.50 to $5 a day on Sonnet 5.5 (appendix B), and
   the reader can change the number. A dollar cap needs a price table kept current; the
   reader's real dollar cap is the spend limit they set in Anthropic's console. Inside a
   turn: at most 30 model calls, 400,000 input tokens, 40,000 output tokens and 2 web
   searches per Explorer call.
4. **Which models does a reader choose from?**
   Recommended: three presets, not a model per agent. "Balanced" (default): Librarian and
   Critic on Claude Sonnet 5.5, Analyst and Explorer on Claude Haiku 5.5. "Best": Claude Opus
   5.5 for Librarian and Critic. "Economy": Claude Haiku 5.5 for all four. Claude Fable 5.2
   is not offered at first (four times Sonnet's price). The default is confirmed or changed
   by the stage 3 comparison.
5. **A reader turns their key on or off in the middle of a conversation. When does it take
   effect?**
   Recommended: on the next message. Every agent within one turn runs on one provider, which
   is how this design reads your "no mixing" decision. The alternative is "at the next new
   chat", which needs the provider stored on the conversation.
6. **The Claude comparison on the eval may not fit the $15 cap as the runner estimates it.
   How should it run?**
   Recommended: run one repeat of the Balanced configuration first (at most about $8,
   expected about $5), read the measured cost per turn with prompt caching, then run the
   other two repeats only if the three together stay under $15. Opus 5.5 is compared only
   with your separate approval (estimated $26 for three repeats with caching).
7. **Books the Explorer finds on Claude come from Anthropic's web search, which returns
   sources. Should the reader see them?**
   Recommended: not in the first version. The reader never sees the search output: they see
   the Librarian's own words about a catalog record that enrichment has checked. Anthropic's
   page says that output shown directly must carry its citations, and that reprocessed
   output should show them "as appropriate" after legal advice. This is your judgement to
   make; the source URLs are kept in the Explorer's result either way.
8. **Before any reader other than you uses their own key, ask Anthropic to confirm it is
   allowed?**
   Recommended: yes, one message to their sales contact. The pages read say developers
   should use API keys, with usage billed to the key's owner and not resold, and forbid
   subscription sign-ins. None says outright that a third-party web app may accept its
   users' API keys. Ask also whether the API credit included with Max, Ultra and Team
   plans may be spent this way: the credit terms limit credits to the account's holder.
   Building and your own testing do not wait.

## Intent

A reader enters their own Claude API key in Settings. From then on the chat agents
(Librarian, Analyst, Critic, Explorer) run on Claude and Anthropic bills that key.
Shelfwright stays on Gemini for everyone else.

Why it matters to the owner: readers who want a stronger model get one at no cost to
Shelfwright, and the eval suite can compare providers on the same cases.

## What exists today

- **The seam.** `chat/turn.py::run_turn` takes an `open_conversation` function and uses
  `asend(message) -> str` and `close()` from what it returns. The web endpoint's opener
  always opens ADK; the eval runner passes its own. [V: `chat/turn.py`, `api/main.py:484`,
  eval branch `evals/runner.py`]
- **A new session every turn,** seeded with history as plain text. Earlier tool calls are
  not carried over. The app note is prefixed to what the agent receives and never stored.
  [V: `agents/runtime.py`, `chat/thread_note.py`]
- **Events.** The backend reports the Librarian as `("agent", "Librarian")` and each tool
  it calls, the specialists included, as `("tool", name)`. A specialist's own tool calls are
  not reported. The browser gets the whole reply as one `text` event. [V: `agents/metering.py`
  docstring, `frontend/src/api/activityLabels.ts`, `chat/stream.py`]
- **No ceilings in web chat.** There is no turn timeout and no call ceiling of its own
  (ADK allows 500 calls per run). [V: `chat/stream.py`; ADK `run_config.py`]
- **What Gemini receives is more than the prompt file.** ADK adds an identity line, and
  the Librarian's earlier replies reach it as another agent's transcript (bug #271).
  Appendix K lists the differences.
- **The mesh.** The Librarian holds the Analyst, Explorer and Critic as ADK `AgentTool`s
  plus ten function tools. The Analyst has an enforced output schema. The Explorer has
  Google Search only and returns JSON as plain text. [V: `agents/services.py`]
- **Tool schemas.** ADK builds them from each function's signature and docstring. The
  command-line Claude backend keeps 13 hand-written copies. [V: `agents/services.py`,
  `agents/backends/claude_tools.py`]
- **Usage.** An ADK plugin writes one row per model call, sub-agents included, always with
  `key_source="app"`, with input and output tokens only. [V: `agents/metering.py`,
  `core/usage.py`, `db/models.py`]
- **Budgets and tiers.** The daily chat limit counts stored reader messages. The `byok`
  tier needs a `user_credentials` row for vendor `gemini`; nothing on main writes that
  table. PR #157, parked, would. [V: `core/budgets.py`, `core/tiers.py`]
- **Turn context.** ContextVars carry the reader, the conversation and the turn into every
  tool. [V: `core/user_context.py`, `core/turn_context.py`]
- **Tools spend Shelfwright's Gemini money themselves.** Search tools embed their targets,
  and adding an uncatalogued book can run a grounded web lookup. A turn on a reader's
  Claude key still makes these calls on Shelfwright's key. [V: `mcp/server.py`,
  `scouts/grounded_llm.py`, ADR-095 on the eval branch]
- **The command-line Claude backend** uses the Claude Agent SDK: it needs the `claude`
  binary, has no turn ids and writes one usage row per turn. Its tool wiring is worth
  copying; its loop, sessions and thread are not. [V: `agents/backends/claude.py`]
- **Prompts.** One Librarian file serves both backends through six placeholders. The ADK
  wording treats the specialists as tools. [V: `agents/prompts.py`, ADR-096]
- **The eval** (branch `feat/193-eval-suite-part1`) builds its records from MLflow traces
  of ADK's spans and prices them from `evals/prices.toml`. Its configuration accepts only
  `backend = "adk"`. [V: `evals/records.py`, `evals/config.py` on that branch]
## Goals

1. One interface that the web chat and the eval use to run a turn on any provider, with a
   conformance suite every backend passes.
2. A Claude backend on the Messages API that behaves like the Gemini one: same tools, same
   prompts, same events, same turn context, usage rows per model call.
3. The eval measures Claude with the same cases, scorers and cost report.
4. A reader can enter, check, replace and remove a Claude key, choose a preset, and see
   which model answered each reply.
5. The reader's spend on their key is bounded per turn and per day.

## Non-goals

- OpenAI (#191), sign-in with a provider account, subscription logins. **(owner)**
- Scouts, enrichment and embeddings on Claude. They stay on Gemini on Shelfwright's key.
  **(owner)** The interface must not make that move harder later (see "Constraints").
- Mixing providers inside a turn. **(owner)**
- Provider-side conversation storage and background calls. **(owner)**
- Token-by-token streaming of the reply to the browser.
- A Claude-tuned prompt. Version 1 sends Claude the same prompt text as Gemini.
- Replacing the command-line Claude backend. It stays as it is until the owner retires it.
- A usage or cost page for the reader. Settings shows estimates only.

## Anti-goals

These make the work a failure even if chat on Claude works.

- **A key leaks.** Into logs, tracebacks, error messages, traces, MLflow, the eval's run
  log, an API response, the database in plain text, a commit, an issue or a chat with an
  assistant.
- **A reader is charged for something they did not ask for.** Only a chat message the
  reader sends may spend on their key. Not enrichment, not checking the key, not retries
  without a limit, not a loop that does not stop.
- **A reader with a broken key is worse off than a reader with no key.**
- **The Gemini path changes behaviour before the baseline is measured,** or stage 1 changes
  it at all.
- **A fallback nobody was told about.** A reply from a different model than the reader
  chose always says so.
- **Two providers' results compared on unequal terms** (different prompt text or tools)
  without the report saying so.

## Constraints

- The owner's decisions on #189 and #192: a thin interface of our own, one adapter per
  provider's native loop; ADK stays as the Gemini adapter; the Claude adapter uses the
  Messages API through the `anthropic` SDK; no LiteLLM or other multi-provider framework;
  Shelfwright's stored transcript is the source of truth. **(owner)**
- The order of work: Gemini baseline, interface, Claude in the eval only, comparison, Claude
  in web chat, reader's key. **(owner)**
- "Provider" means the chat agents for now; later the owner wants every agent on one
  provider. **(owner)** So nothing outside the Gemini adapter may assume Gemini: usage
  records, tools and routing are described in neutral terms. **(call)**
- Repo rules: tests first, warnings are errors, dependencies only through `uv.lock`, a new
  dependency goes to the owner with pros and cons, frontend changes need screenshots or a
  mock-up before merge, prod changes need the owner's go-ahead each time.
- Privacy: reader data and keys never appear in logs, commits, issues or chats.

## Approaches

Seven choices. Each lists the real options and a recommendation.

### 1. The shape of the interface

- **a. Name what exists.** Keep `open_conversation(...)` returning `asend` and `close`; add
  a protocol, a registry and a conformance suite. Smallest change, but "how does a backend
  report usage" stays unwritten.
- **b. An explicit contract around the same seam.** One request object in, the same `asend`
  and `close` out, and written rules for events, usage, turn context, tools and errors. The
  Gemini adapter is today's code behind it, unchanged.
- **c. A full event stream.** `asend` becomes a stream of typed events. It prepares token
  streaming but rewrites `run_turn` and `sse_turn`, more change to the Gemini path than
  this arc needs.

**Recommended: b (call).** It is the smallest shape that lets a second backend be judged.

```python
class ChatBackend(Protocol):
    name: str                                  # "gemini" or "claude"
    async def open(self, request: TurnRequest) -> ChatConversation: ...

class ChatConversation(Protocol):
    async def asend(self, message: str) -> str: ...   # one turn; returns the reply
    def close(self) -> None: ...                       # idempotent

@dataclass(frozen=True)
class TurnRequest:
    user_id: str
    session_id: str                            # the conversation id, hex
    history: list[dict]                        # stored turns, plain text, oldest first
    on_event: Callable[[str, str], None] | None
    route: Route                               # provider, model per agent, whose key
```

Names are illustrative. A Gemini route holds the provider and whose key pays; Gemini's
models stay environment-driven. `plan_turn` builds the route for the web and the eval
passes its own. **(lead; appendix J)** The rules every backend follows:

- **Events.** The shape ADK produces today **(lead)**: `("agent", "Librarian")`, then
  `("tool", name)` for each tool the Librarian calls, the specialists included (`Analyst`,
  `Critic`, `Explorer`). A specialist's own tool calls are not reported. Richer events are
  a later change for both backends.
- **Tools from one source.** A registry lists each agent's tools once. A tool's name,
  parameters and description come from the function's signature and docstring, which is
  what ADK already reads. The Claude adapter generates its JSON schemas from the registry.
  In stage 1 the registry is a second list beside `agents/services.py`, which does not
  change; a test compares the two, tool by tool. **(lead)** Not chosen: hand-written
  schemas for both, and converting ADK's declarations for Claude.
- **Usage.** One usage row per model call through `core/usage.record_llm_call`, with the
  conversation and whose key paid passed as arguments. Whose key paid is never read from a
  ContextVar: tools inside the turn make their own Gemini calls on Shelfwright's key and
  would inherit it.
- **Turn context.** `run_turn` sets the reader, conversation and turn before it opens the
  backend, as today. A backend runs every tool, sub-agents' tools and parallel calls
  included, in a context that inherits them.
- **Errors.** One error type with a kind (appendix C), whether any tool had run, and a
  message that is safe to log. No SDK exception object leaves an adapter. This binds new
  backends; ADK keeps raising what it raises today. **(lead)**

The conformance suite (appendix H) checks these rules on every backend with a scripted fake
model and no network.

### 2. How sub-agents run on Claude

- **a. In our own loop.** The Analyst, Critic and Explorer are tools of the Librarian, named
  as in ADK. When the Librarian calls one, our code runs a second Messages loop with that
  agent's prompt, tools and model and returns its final text as the tool result.
- **b. The SDK's tool runner,** a helper that runs the loop. Less code, but ceilings, usage
  rows, events and spans would hang off its hooks, and it sits in the SDK's beta namespace
  (appendix G).
- **c. Managed Agents multi-agent sessions.** Anthropic runs the loop and stores the
  session, which is the provider-side storage the owner ruled out.
- **d. No sub-agents:** the Librarian gets every tool and the search. That is a different
  system from the Gemini mesh, so the comparison would not be like for like.

**Recommended: a (call).** The loop is the documented one: send; run each `tool_use` block;
return one `tool_result` per block in a single user message; repeat until the stop reason
is not `tool_use`. A failed or invalid call returns a result marked `is_error`.
[V: Handle tool calls] Appendix I lists what the loop must respect.

**a and b compared (added 2026-12-16 at the owner's request).** [V: Tool runner (SDK), read
2026-12-16] The tool runner is a helper in the SDK's beta namespace
(`client.beta.messages.tool_runner`), in beta on every model and platform.

| | a. Our own loop | b. The SDK's tool runner |
|---|---|---|
| Who writes the loop | We do: about 60 to 100 lines | The SDK: send, run the tools, append the results, repeat |
| Tool definitions | Our registry builds the JSON schemas | `@beta_async_tool` reads each function's type hints and docstring, the same source ADK reads |
| A tool that raises | We choose: an `is_error` result, or end the turn | Caught and returned to Claude as an `is_error` result with the exception's type and message; the Python SDK logs the stack trace |
| Seeing each model call (usage row, span, event) | Directly, in our loop | In the body of `for message in runner:`, once per model call |
| Stopping at a ceiling | Between any two steps | `max_iterations`, or `break` in the loop body, between model calls |
| Changing a tool result before Claude sees it | Directly | `generate_tool_call_response()` then `append_messages()`; we then own the history for that step |
| Streaming the reply later | `client.messages.stream` in our loop | `stream=True`: each step yields a stream |
| Long conversations | Not needed: a turn is rebuilt from stored text | Built-in compaction helpers, which this design would not use |
| Parallel tool calls: run together, in a context that inherits the turn's reader and conversation | We write it, and test it | Not stated on the page |
| API surface | Stable `messages` API | Beta namespace and `Beta*` types; can change between SDK releases |

What b saves is the loop itself, which is the simplest part. Usage rows, ceilings, events,
spans for the eval, the error kinds and the nested sub-agent runs are ours to write either
way: with b they hang off the loop body and the tool functions instead of sitting in one
place. What b adds that a does not: schemas derived by Anthropic's own code, error wrapping
and logging we do not have to write, and whatever the runner gains later for free.

What could go wrong with b: a beta surface changing under a locked SDK version is caught
by the conformance suite at upgrade time, so the cost is a fix at an upgrade, not a
surprise in production. The real unknowns are behaviours the page does not state.

**How it is decided (call):** approach 1's contract hides this choice inside the Claude
adapter, so it can change later without touching anything else. Stage 2 opens with a spike
of a few hours against the scripted fake client, with no network and no cost. b is used if
all four hold, otherwise a:
1. tool calls made in parallel run concurrently, in a context that inherits the turn's
   reader, conversation and turn ids;
2. every model call's usage can be recorded from the loop body, including the last call of
   a turn and a call that is cut off;
3. a ceiling can end the turn between model calls, and a tool can end the turn on purpose
   (a refusal that must stop it) without the runner turning that into a result for Claude;
4. a specialist run as a nested runner inside a tool function reports its own usage and
   spans under the right agent name.

### 3. How the Explorer searches, and how the Analyst's output is enforced

**Explorer.** Options: (a) Anthropic's web search tool on the reader's key, at $10 per
1,000 searches plus the results as input tokens [V: Web search tool]; (b) keep Google
Search on Gemini, ruled out by one provider per turn **(owner)**; (c) a search tool of our
own, which Shelfwright would pay for.

**Recommended: a (call),** the basic version, called directly, with `max_uses: 2` to match
the prompt's search budget. The Explorer's request holds only the search tool, so server
tools and ours never share a request. [V: Server tools] Its JSON is not enforced, as
today: the Gemini chat Explorer returns JSON as plain text (an ADK limit, not Gemini's; see
"The Gemini Explorer" below). [V: `agents/services.py`]
The pages imply that JSON output cannot be combined with web search's citations but do not
say so outright (appendix G). If the eval shows malformed lists, add a second, search-free
call that puts the notes into the schema.

**Analyst.** Options: (a) JSON output (`output_config.format` with the `Targets` schema) in
the same request as its one tool; the grammar applies to the final answer only
[V: Structured outputs]; (b) a forced "answer" tool, which returns a 400 on the models
offered [V: Claude API errors]; (c) prompt only, parsed leniently.

**Recommended: a (call),** validated against `Targets` in our code as well. A refusal or a
cut-off answer can break the schema; the Analyst then returns an error result.
[V: Structured outputs, "Invalid outputs"]

**Who pays for search (added 2026-12-16).** The reader's key does. Web search is not a
separate product or account: each search is billed to the organization that owns the key,
on the same bill as its tokens, at $10 per 1,000 searches, and the results count as input
tokens. A search that fails is not billed. Search is on for an organization unless its
administrator has switched it off in the Claude Console; a request with the tool then
fails with a 400 that says web search is not enabled. [V: Web search tool, "How to use web
search" and "Usage and pricing", read 2026-12-16] In that case the Explorer returns an
error result that says so, the Librarian carries on from the catalog, and Settings tells
the reader how to switch search on. **(call)**

**The Critic (added 2026-12-16).** In web chat the Gemini Critic returns plain text: it is
built without an output schema, and the Librarian reads what it says. Only the one-shot
pipeline gives it the `CriticVerdict` schema. [V: `agents/services.py`] On Claude the
Critic has only our own tools, so its output could be enforced exactly as the Analyst's
is. **Recommended (call): plain text on Claude at first,** so the comparison with Gemini is
like for like. Enforcing `CriticVerdict` in web chat, on both providers, is a separate
change worth its own eval run: the baseline rehearsal saw the Librarian present invented
or mismatched work ids, and a verdict that carries each pick's work id is a direct answer
to that.

**The probe (added 2026-12-16).** The eval only shows whether the Explorer's lists come
back well formed; it does not answer whether the API accepts search and enforced JSON in
one request. Citations are always on for web search [V: Web search tool, "Citations"] and
JSON output does not combine with citations, so the request is either rejected or one of
the two is dropped. Four calls on the owner's key, a few cents in all, settle it before
stage 2 is planned: search with a JSON schema on Haiku 5.5 and on Sonnet 5.5; search
without a schema (today's Explorer shape); and one tool of ours with a JSON schema (the
Analyst's and the Critic's shape). The script is written and waits for the key. If search
and a schema combine, the Explorer's list is enforced in one call. If not, the design
stands: plain-text JSON as today, and a second search-free call only if the eval shows
malformed lists.

**The probe: result (run 2026-12-16 on the owner's key, four calls, about ten cents).**
One call of each shape, so this shows what the API accepts, not how often it holds.

| Call | Accepted | What came back |
|---|---|---|
| Search + JSON schema, Haiku 5.5 | yes | 2 searches, then one text block that parses as JSON and has the schema's keys. No citations. |
| Search + JSON schema, Sonnet 5.5 | yes | the same |
| Search, no schema, Haiku 5.5 (the plain-text shape) | yes | the list wrapped in a Markdown code fence, so it does not parse as it stands |
| One tool of ours + JSON schema, Haiku 5.5 | yes | the model called the tool first; the final answer was not exercised |

**So the Explorer on Claude sends its list under a JSON schema, in the same request as the
search.** This replaces "its JSON is not enforced" above. No second call is needed.
Citations do not come back when a schema is set, so the source of each book is a field of
the schema (`source_url`), which is what the reader-facing decision (sources kept, not
shown) needs. Each search call carried about 21,000 input tokens of results. Not checked:
whether the URLs in that field are the pages actually searched, and how often the schema
holds over many calls; the stage 2 smoke run looks at both. The Analyst's shape is
accepted; its final answer under the schema is exercised in stage 2's unit and smoke
tests.

**The Gemini Explorer (corrected 2026-12-16).** Gemini itself accepts a schema together
with search: the grounded scouts have run that way since PR #248 (schema plus search on
the Interactions API, ADR-093). The chat Explorer still returns its list as plain text for
a narrower reason: ADK enforces `output_schema` through function calling, and one request
cannot carry function calling and the built-in search tool. [V: `agents/services.py`,
`ExplorerAgent`] Moving the chat Explorer to an enforced list is an open follow-up from
#248 and belongs with the "Interactions on" eval configuration in eval part 2. If that
lands before stage 3, both Explorers are enforced and the comparison is like for like on
this point. If it does not, the stage 3 report names the difference with the others in
appendix K.

### 4. Where the key lives and how it is protected

- **a. The parked store's design:** the existing `user_credentials` table, encrypted with
  Cloud KMS. Needs `google-cloud-kms` and one infra script. [V: `db/models.py`, `feat/byok`]
- **b. The same KMS over REST,** signed with `google-auth`, already installed. No new
  dependency; a small client of our own. [I]
- **c. Encrypt in the app** with `cryptography` and a master key from Secret Manager. No
  new dependency or network call, but the master key sits in every instance and no
  decryption is recorded. [I]
- **d. One Secret Manager secret per reader.** Wide permissions and a new client library.
  [I]

**Recommended: a, lifted out of #157 now (call; question 2).** Appendix E lists what is
reused, what is not, and how a key is checked, replaced and removed. Two additions:

- The ciphertext is bound to the reader and the vendor, so a row copied onto another reader
  cannot be decrypted as theirs. The parked code does not do this. [V: `feat/byok`]
- **Who can decrypt, and when:** only the API service's account, only to check a key the
  reader has just entered and at the start of that reader's own chat turn. The plaintext
  lives in memory for the turn, in an object that prints as `***`. Jobs, the eval and the
  enrichment handlers never decrypt.

### 5. Routing, what the reader controls, and failure

**Routing.** The endpoint resolves the route first, then applies the budget check for
that route, then starts the stream **(lead)**:

1. the reader has a stored Claude key, switched on, not marked "not working", and today's
   own-key turns are under their cap: Claude on the reader's key;
2. otherwise: Gemini on Shelfwright's key, as today.

(Stage 4 adds a case for the owner's testing: an allow-listed account on a key held in
Secret Manager.) The route is fixed for the turn.

**What the reader controls (call).** Per account: the key, on or off, the preset, the daily
cap. Nothing per conversation: nobody asked for it. Every reply shows which model answered
and whose key paid.

**The key outlives every switch (owner, 2026-12-16).** Only the reader pressing Remove
deletes a stored key. Switching Claude off keeps it: the reader may want their credit for
something else for a while, or may have run out. A key with no credit, at its spend limit
or past the daily cap is marked and skipped, never deleted. Off and "not working" are two
separate things on the row: off is the reader's choice and is never changed by the app;
"not working" is the app's finding and clears when the key works again.

**When the key fails.**
- **a. Fall back silently.** Hides a broken key and a change of model. An anti-goal.
- **b. Fall back and say so.**
- **c. Stop and say so,** with a button to carry on with the standard model.

**Recommended (call; question 1): b when the key itself fails as the turn starts; stop and
say so when a turn fails part-way.** The line is "has any tool run". An invalid key, no
credit or a spend limit fails on the first request, before any tool, so answering on Gemini
is safe. After tools have run, the turn cannot be retried elsewhere: the presenting and
saving tools have already written. [V: `chat/turn.py`; tool writes are separate from the
transcript] The backend's error says whether any tool had run, and the fallback itself
lives in `run_turn`, which sends a notice event and opens the Gemini backend. **(lead)**
Whether it may do so for a reader with no free turns left is question 1. A key that failed
is marked "not working" and from then on counts as no key, under the free limit, until it
works again (tried after a wait, or when the reader asks).

**Switching provider, conversation state and dormancy.** A conversation is provider-neutral
between turns: each turn is rebuilt from stored text and the app note, and no provider
keeps state. [V: `agents/runtime.py`, `chat/thread_note.py`]
- **#182** (state in Postgres, rendered into the app note). The app owns the state, so both
  providers read the same note. It sits at the end of the prompt, so it does not disturb
  Claude's cached prefix. [I]
- **#264** (dormant after 12 hours, resumable for 7 days). A resumed conversation uses the
  reader's setting at that moment; nothing provider-specific is revived. Claude's cache
  has expired, so the first call pays the uncached rate once. [V: Prompt caching]
- **A switch in mid-conversation** takes effect on the next message (question 5).

### 6. Spend protection on the reader's key

Inside a turn (call):

| Ceiling | Value | Why |
|---|---|---|
| Model calls, all agents together | 30 | A recommendation turn is 8 to 14 today |
| Input tokens, summed | 400,000 | Four times the top of today's range |
| Output tokens, summed | 40,000 | Thinking is billed as output |
| Web searches per Explorer call | 2 | The Explorer prompt's own budget |
| Automatic retries per model call | 1 | Never for a key, credit or spend-limit error |
| Whole turn | 240 seconds | The eval uses 300 |

The most one turn can cost at these ceilings: on Sonnet 5.5, 0.4M input at $2 plus 0.04M
output at $10, which is $1.20; on Opus 5.5, $1.60 plus $0.80, which is $2.40. Ceilings are
checked after each call, so the last call can run a little over. Hitting one ends the turn
with a message. Other options were a ceiling on calls only (output is then unbounded) and
no ceiling beyond the turn timeout. These are far tighter than Gemini web chat, which has
none today. That is deliberate, since the reader pays; giving Gemini the same ceilings is
a separate decision after the baseline. **(lead)**

Per day: a cap in turns on the reader's key, default 30 (question 3). The other option, a
cap in estimated dollars, needs a price table kept current. At the cap the reader is told,
and further turns that day run on the standard model under the usual free limit. The cap
counts attempted turns, not stored replies: a turn that failed part-way has already spent
money (appendix J has the query). **(lead)**

What Shelfwright's own limits do for such a reader (call):
- A turn answered on the reader's key does not count toward the tier's daily chat limit. A
  fixed bound of 200 own-key turns a day applies instead, because each turn still costs
  Shelfwright embeddings and sometimes a web lookup.
- The grounded-call and import budgets do not change. The `byok` tier's tenfold budgets
  must not be given for holding a Claude key. [V: `core/tiers.py`]
- Each stored reply records the provider, the model, whose key paid and any fallback
  reason, for the free limit's count and the label under each reply (appendix J).

The reader is told about the two real controls: a spend limit in Anthropic's console, and a
key in its own workspace with its own limit. [V: Rate limits; API credits page]

**Anthropic's usage figures (considered 2026-12-16, not part of this design).** The owner
asked whether Shelfwright could read usage from Anthropic and work out dollars from it.
Anthropic has a Usage and Cost Analytics API, but it needs an Admin API key or an
organization-admin token, a credential that can also manage the organization's members
and keys. An individual Console account cannot create one at all. [V: Usage and Cost
Analytics API; Admin API keys and tokens, read 2026-12-16] So it cannot work for most
readers, and for the rest it would mean holding far more power over their account than a
chat needs. The settings check already refuses Admin keys, and that stays. Dollars shown
to a reader would have to come from our own usage rows and a price table; the turn cap
avoids needing either.

**Checking our cost figure (owner, 2026-12-16).** For the owner's own key the console is
the check. The eval's Claude runs use a key in a workspace of its own, so the console's
cost for that workspace covers those runs and nothing else. After the first run (one
repeat of Balanced), the dollars computed from our usage rows and the prices file are
compared with the console's figure. A gap of more than a few percent is explained before
any larger run, and before Best is proposed.

### 7. Usage rows when the reader's key pays

Options: one row per turn (as the command-line Claude backend does), or one per model call
(as ADK does). **Recommended: one per model call (call),** so both providers are metered
alike and the eval's cross-check works.

- Vendor `anthropic`, the model that answered, the conversation and the turn, and
  `key_source = "reader"`. `app` stays the value for any key Shelfwright or its operator
  supplies, the owner's key in the eval and in stage 4 included. `byok` is left to the
  parked Gemini work. **(lead)** [V: `db/models.py`]
- `input_tokens` holds all input: uncached plus cache reads plus cache writes. Anthropic's
  own `input_tokens` counts only the uncached part, so the adapter adds the three and the
  column means the same for both providers. [V: Prompt caching, "Tracking cache
  performance"]
- New nullable columns for the turn id, cache reads, cache writes and web searches.
  Without them a Claude turn cannot be counted or priced afterwards.
- Shelfwright's budgets already ignore rows whose `key_source` is not `app`.
  [V: `core/budgets.py:54`]

## How a turn runs on Claude

Appendix I walks through a turn step by step. What matters for the comparison:

The same prompt file text is sent to both providers **(call)**; the ADK wording fits,
because the specialists are tools here too. What each model receives is still not the
same **(lead)**. ADK adds an identity line to every agent, and because of bug #271 it shows
the Librarian its own earlier replies as another agent's transcript. The Claude adapter
sends clean input and does not copy that framing. So the stage 3 comparison is "model plus
framing": appendix K lists each difference and the report must name them. Bug #271, the
largest one, was fixed before the baseline (PR #274, 2026-12-16), so the identity line is
what remains. The prompt's capitals ("ALWAYS", "NEVER") may make Claude apply rules too
widely [I]; if so, a short provider note appended to the shared file is preferred over a
second copy of the prompt (ADR-096 rejected two copies).

## The settings screen

A text sketch. A clickable mock-up comes before the frontend work merges. **(owner,
2026-12-16)** The sketch is sufficient; the on/off control is a toggle switch; the presets
carry an info tooltip saying which model runs which agent and the rough cost; switching
off keeps the saved key, shown as "saved, switched off".

```
Settings

Libraries
  (as today)

Your own Claude key                                        Off (o    ) On
  Run the Librarian on Claude, billed by Anthropic to your key.
  Finding and analysing new books still runs on Shelfwright's own models.

  No key yet:
    1. Create a key at platform.claude.com (link). Give it its own workspace
       and set a spend limit there (how, link).
    2. Paste it here:  [ ••••••••••••••••••••• ]          [ Check and save ]
    We check that the key works. We do not check your credit balance.
    We store it encrypted. Nobody can read it back, including you.

  Key saved:
    Key ending ...4f2a   Saved 16 Dec 2026   Working            [ Replace ] [ Remove ]
    Model     ( ) Economy   (o) Balanced   ( ) Best
              Balanced: about 8 to 17 cents for a set of recommendations (estimate).
              A web search adds about 1 to 2 cents.
    Daily cap [ 30 ] replies a day on your key. After that, Shelfwright's
              standard model answers until tomorrow.
    Each reply shows which model answered.

  Key not working:
    Key ending ...4f2a   Not working since 14:02: Anthropic says this key has no credit.
    Your chats are answered by Shelfwright's standard model, within the free daily limit.
    [ Try again ]  [ Replace ]  [ Remove ]   Add credit (link)

  Checking a key that fails:
    "Anthropic did not accept this key." / "This is an Admin key. Create a normal API key."
    / "This key covers a whole organization. Create one for a single workspace."
    Nothing is saved.
```

In chat, under each reply: a small label such as "Claude Sonnet 5.5, your key" or, after a
fallback, "Standard model. Your Claude key was not accepted (open Settings)."

## Staged delivery

Each stage is one or more PRs with its own plan. No stage starts before the one above it
is merged.

**Stage 0. The Gemini baseline is measured.** Not part of this design. It is the gate:
nothing below merges before the baseline run is recorded, and stage 1 waits for the eval
part 1 branch to merge, because both touch the opener. Bug #271 was fixed on 2026-12-16
(PR #274), before the baseline, at the owner's direction, so the baseline already has it.

**Stage 1. The interface, with no behaviour change (#189).**
- Ships: the protocol, the request object with its route, a registry of backends, the tool
  registry as a second list, the error type for later backends, the conformance suite, and
  ADK registered as the `gemini` backend. Nothing wraps ADK: it raises what it raises
  today. **(lead)**
- Proven safe by: the existing prompt hashes (ADR-096); a snapshot of every tool declaration
  ADK builds, captured from main before the change and compared after; a scripted fake
  model driven through the real ADK runner before and after (same events, usage rows and
  stored messages); the conformance suite on the ADK backend; optionally the baseline run
  again (up to $6).
- Must not change: any prompt text, `agents/services.py`, `agents/metering.py`, the body of
  `LibrarianConversation.asend`, ADK's exceptions, what `sse_turn` logs, the eval's ceiling
  detection, the SSE events, anything the reader sees.

**Stage 2. The Claude adapter, usable from the eval only (#190, first half).**
- Ships: the `anthropic` dependency, the Claude backend (loop, sub-agents, search, Analyst
  output, usage rows, spans), the eval's second backend (appendix A) with its tracing
  refusals and ceiling detection (appendix J), Claude prices in the prices file. The web
  app cannot select it.
- Proven safe by: the conformance suite on a fake Anthropic client; unit tests of the loop;
  the eval's trace fixture test with a Claude trace; a smoke run of three cases on the
  owner's key; the adversarial review pass the repo asks for on loop and retry code.
- Must not change: the Gemini path. `AGENT_BACKEND` and the command-line Claude backend are
  untouched.

**Stage 3. The comparison.** Runs the suite on Claude (question 6) with ceilings matched to
the Gemini eval run, and reports it against the baseline. The report names the framing
differences (appendix K) and says how many Claude turns would have passed the product
ceilings. **(lead)** Decides the default preset and whether the shared prompt holds up. No
product change.

**Stage 4. Claude in web chat (#190, second half).**
- Ships: routing in `plan_turn`, the per-reply label, the typed error kinds in the SSE
  stream, the message and usage columns (appendix J), and an allow-list so that only the
  owner's account runs on Claude, on a key the owner puts in Secret Manager.
- Proven safe by: the conformance suite; API tests of routing and of every error kind;
  the owner using it. With the allow-list empty the service behaves exactly as before; a
  test pins that.
- Must not change: what any reader other than the owner gets.

**Stage 5. The reader's own key (#192).**
- Ships: the key store, the endpoints, the Settings section, the daily cap, fallback with
  notice, and the limits for own-key readers.
- Proven safe by: the leak tests below; `db_integration` tests of save, replace, remove and
  of budgets ignoring own-key rows; if any tool or job has to run before the migration, a
  test of it against the schema without the new columns (the repo's rule 11); screenshots
  (phone and desktop, light and dark); the owner's own key in prod before any other reader
  is told.
- Must not change: chat for a reader without a key.

## Security and privacy

- **The key travels one way.** The browser sends it once over HTTPS in a request body, never
  in a URL. No endpoint returns it or any part but the four-character hint.
- **At rest:** KMS ciphertext only, bound to the reader and vendor.
- **In memory:** only for a key check and for the reader's own turn, in a type that hides
  its value when printed or serialized. It is passed as an argument, never put in the
  environment or a ContextVar, so no tool can read it.
- **Logs and errors.** The adapter catches every SDK exception and raises our own, with no
  chain, so no request object (which holds the header) reaches a generic handler. The save
  endpoint's validation errors must not echo the submitted value; FastAPI's default error
  body can include the input. [I: to be pinned by a test] SDK debug logging stays off in
  the service.
- **Traces.** The SDK emits OpenTelemetry spans by default when a tracer provider is
  registered, and sends trace headers and baggage to Anthropic with each request. Both are
  switched off for web chat. [V: Set up OpenTelemetry with the Anthropic SDK] In the eval
  the spans are ours (appendix A) and contain no key. The eval records a fingerprint of
  the Anthropic key, never the key, as it does for the Gemini key. [V: ADR-095]
- **What goes to Anthropic on an own-key turn:** the prompts, the reader's message, up to
  30 earlier messages, the app note (titles and work ids of pitched books) and tool results
  (catalog data and the reader's own history and list). It goes under the reader's own
  agreement with Anthropic. Settings says this in one sentence. Anthropic's standard
  retention was not looked up (appendix G).
- **What does not:** other readers' data; the reader's email or name (no tool returns
  them); anything from enrichment.
- **Abuse.** A stored key is used only for its owner's turns. The save endpoint is rate
  limited so it cannot be used to test stolen keys in bulk.
- **Leaving.** Remove deletes the ciphertext at once. Settings also tells the reader that
  deleting the key in Anthropic's console is what ends its use everywhere.

## Testing strategy

- **Unit (most of it).** Schema generation from signatures; the loop on a fake client
  (tool calls, parallel calls, error results, each stop reason, each ceiling, cancellation,
  retry rules); usage arithmetic; routing; the error-kind mapping; key checks; the crypto
  module on a fake KMS.
- **Conformance.** The suite in appendix H, run on both backends with fakes, in CI.
- **Leak tests.** A canary key is pushed through save, a successful turn, each failing turn
  and the eval's run log; the test fails if the canary appears in any log record, exception
  text, `repr`, span attribute, usage row or API response.
- **Database.** `db_integration` tests for the store, the new columns and the budgets, run
  first in CI as usual.
- **Eval.** The existing cases, unchanged. Two things are worth adding as cases only if
  stage 3 shows a gap: a turn where two tools are called in parallel, and an Explorer turn
  that needs the second search.
- **Frontend.** Tests of the Settings states and of the reply label.
- **What needs the owner's real key:** the stage 2 smoke run, the stage 3 comparison, one
  trial of JSON output together with web search (appendix G), the real "no credit" and
  "spend limit" responses (by setting a tiny workspace limit), and stage 4 and 5 in prod.
  The key is in the environment or Secret Manager only. Everything else runs on fakes.

## Cost to Shelfwright

The owner's API key pays for the eval's Claude runs; they count against the standing
budget of $15 a comparison and $60 a month.

| Stage | Paid work | Estimate |
|---|---|---|
| 0 | Gemini baseline | up to $6 (its cap) [V: `evals/configs/baseline.toml`] |
| 1 | None required. Optional baseline re-run | $0, or up to $6 |
| 2 | Smoke run, three cases, Balanced | under $1 |
| 3 | Balanced, one repeat, then two more | at most about $8 (expected about $5), then about $9 if within the cap |
| 3 | Economy, three repeats (optional) | about $3 |
| 4, 5 | The owner's own chat turns | cents |
| 5 | Readers' turns on their own keys | $0 for the model. Embeddings and lookups as today |

Appendix B has the arithmetic. The runner's estimate ignores caching on purpose. For
Sonnet it reads about $17 for three repeats with today's constants, and about $24 with the
margins this design adds for Claude, so it would refuse the run under the $15 cap. That is
why question 6 asks for one repeat first. A month with the baseline, the smoke run, the
Balanced comparison and Economy comes to about $24 to $27.

## New dependencies

**`anthropic` (stage 2).** Version checked: 2.21.0, released 2026-12-14. [V: PyPI]
- For: the official SDK; typed errors, retries, streaming helpers and the JSON output helper
  come with it; Apache-2.0 by its PyPI metadata; Python 3.10 or later (the repo needs
  3.11). Its eight dependencies (`anyio`, `docstring-parser`, `httpx2`, `jiter`,
  `opentelemetry-api`, `pydantic`, `sniffio`, `typing-extensions`) are all in `uv.lock`
  already. [V: PyPI metadata; `uv.lock`]
- Against: it releases often, so the lock will move; its tracing is beta and its span names
  can change (this design does not rely on them); the wheel is about 3 MB; `jiter` is in
  the lock today only through the dev extra, so the prod image gains `anthropic` and
  probably `jiter`. [V: PyPI; I for the image]
- The alternative, plain HTTP calls with `httpx`, means writing the event-stream parsing,
  retry rules and error types ourselves.
- Suggested constraint: `anthropic>=2.21,<3`.

**`google-cloud-kms` (stage 5, if question 2 is "yes" to the library).** Version checked:
3.19.0. [V: PyPI]
- For: Google's own client; Apache-2.0; all of its dependencies are in the lock already;
  #157's code and tests were written against it. [V: PyPI metadata; `uv.lock`]
- Against: one more Google client in the prod image for two calls.
- The alternative with no new dependency is option b of "Where the key lives".

No other package is added. LiteLLM is not used. **(owner)**

## Left to the builder

- The module layout and names of the interface, registry and adapters.
- How schemas are generated from signatures, and how enumerated values (reading status,
  format) reach Claude. Today they are in the docstrings for Gemini and in hand-written
  lists for the command-line Claude backend.
- The exact parameter schema ADK gives a specialist tool, to mirror it on Claude.
- Cache settings: where the breakpoints go and whether the one-hour lifetime pays for a
  chat whose turns are minutes apart. Measure with the cache token fields.
- The effort setting per agent (a configuration value; stage 3 measures it).
- Handling of the `refusal`, `max_tokens` and `pause_turn` stop reasons, and whether to use
  Anthropic's server-side fallback for refusals (a beta).
- One client per turn or a shared client with a per-request key.
- The wait before a "not working" key is tried again, and whether a repeated agent event
  after a fallback is suppressed.
- The shape of the new columns and the migration, and where the reader's settings live.
- Wording of every message the reader sees.
- An ADR per stage, and the entries in `docs/project_notes/`.

## Residual risks

- **Terms.** No page read states that a third-party app may take its users' API keys, or
  that plan credits may be spent through one (question 8). #192 assumes both. **(owner,
  2026-12-16)** Accepted: Anthropic is not asked first, and the feature is withdrawn if
  Anthropic objects.
- **New Anthropic accounts have low limits.** A new organization may start below the
  standard limits, and a sharp rise in usage can be refused even under the limits. A turn
  makes 8 to 14 calls in a burst, so a reader's first turns may be rate limited. [V: Rate
  limits, "About rate limits" and "Ramp limits"]
- **Cost estimates are rough.** They use Gemini's token counts. Claude's current tokenizer
  produces about 30% more tokens than its older one for the same text; how it compares
  with Gemini's is not known. Thinking adds output tokens. [V: Pricing; I]
- **The shared prompt may suit Claude less well.** Measured in stage 3, not assumed.
- **Parallel tool calls.** Claude can call several tools at once. Two writes in one step
  have not been exercised on this code path. [I]
- **A fallback changes the model in the middle of a chat.** The reader is told, but the
  two models may answer differently.
- **Our caps are estimates of turns, not dollars.** Only Anthropic's own spend limit is a
  hard stop.
- **A turn on the reader's key still costs Shelfwright a little** (embeddings, lookups).
- **Web search can be switched off in the reader's Anthropic organization.** The Explorer
  then reports that search is unavailable and the Librarian carries on from the catalog.
  [V: Web search tool, "How to use web search"]
- **KMS is on the path of every own-key turn.** If KMS is down, such a turn is answered on
  Gemini with the notice.

## Still the owner's to confirm

The eight questions are answered ("Owner's decisions"). Still open: the spike that picks
the loop (approach 2), the probe (approach 3), and these **(call)** items:
- per account controls only, with a label under each reply;
- own-key turns do not count toward the tier's daily chat limit, with a fixed bound of 200;
- the `byok` tier is not given for a Claude key;
- the same prompt text for both providers in version 1;
- new columns on `usage` and `messages`;
- stage 4's allow-list on a key in Secret Manager for the owner's testing;
- the command-line Claude backend stays as it is;
- every **(lead)** ruling, collected in appendix J and appendix K.

## Appendix A. What the Claude adapter must emit for the eval

The eval builds records from spans under the runner's `turn` span and never from the
provider's objects. [V: `evals/records.py`, `evals/runner.py` on the eval branch] The Claude
adapter writes its own spans to the same names, in the current trace context. The SDK's
own spans are switched off for the eval client: they are beta, they use the operation name
`chat` where the records look for `generate_content`, and they carry no agent name.
[V: OpenTelemetry span reference]

| The record needs | Read from | The Claude adapter writes |
|---|---|---|
| A model call | a span with `gen_ai.operation.name = "generate_content"` | one such span per Messages request |
| Its agent | `gen_ai.agent.name` on the span or an ancestor | a span per agent run carrying `Librarian`, `Analyst`, `Critic` or `Explorer` |
| Requested model | `gen_ai.request.model` | the model id sent |
| Input tokens | `gen_ai.usage.input_tokens`, cached part included | uncached plus cache read plus cache write |
| Cached input | `gen_ai.usage.cache_read.input_tokens` | `cache_read_input_tokens` |
| Output tokens | `gen_ai.usage.output_tokens` | `output_tokens` (thinking included) |
| Answering model | `shelfwright.model_version`, a list on the agent span, one entry per call in order | the response's `model` |
| Searches | `shelfwright.search_queries`, same form | `usage.server_tool_use.web_search_requests`; `-1` for agents without search |
| A tool call | a span with `gen_ai.operation.name = "execute_tool"` and `gen_ai.tool.name`, `gen_ai.tool.type`, `gen_ai.tool.call.arguments`, `gen_ai.tool.call.result` | one per tool call; arguments and result as JSON |
| A specialist call | a tool span named `Analyst`, `Critic` or `Explorer`, with that agent's spans beneath it | the same |
| Nothing for output plumbing | spans of type `SetModelResponseTool` are skipped | no span: the Analyst's JSON is the answer itself |

The two list attributes must have exactly one entry per model call of that agent run, or
the records drop them all. [V: `records._model_facts_by_span`]

Changes the eval itself needs, all small [V: `evals/config.py` on the eval branch]:
- `EvalConfig.backend` accepts only `"adk"`; add `"claude"`, and an opener per backend
  beside `open_eval_conversation`.
- Models are applied through Gemini's setting names; make that per backend.
- Prices: add a cache-write rate per model and a `cache_write_input_tokens` field on the
  model call (Anthropic bills cache writes above the input rate, which the file cannot
  express today); make the search price per provider ($14 per 1,000 for Google, $10 for
  Anthropic).
- `billed_searches` bills every Explorer call at least two searches, a Gemini assumption.
  For Claude use the exact count.
- The usage cross-check compares the usage table with the traces per model name, so the
  usage row and the span must name the model the same way.
- Record a fingerprint of the Anthropic key in the run's parameters. Refuse a key in a
  configuration's `settings`.
- The cost estimate's token constants come from a Gemini turn; apply a margin for Claude
  until stage 3 has measured it.

## Appendix B. Models, prices and what a turn costs

Prices per million tokens. [V: Pricing]

| Model | Id | Input | Cache write (5 min) | Cache read | Output |
|---|---|---|---|---|---|
| Claude Haiku 5.5 (prompts up to 100k tokens) | `claude-haiku-5-5` | $0.10 | $0.125 | $0.01 | $0.50 |
| Claude Sonnet 5.5 | `claude-sonnet-5-5` | $2 | $2.50 | $0.10 | $10 |
| Claude Opus 5.5 | `claude-opus-5-5` | $4 | $5 | $0.20 | $20 |
| Claude Fable 5.2 | `claude-fable-5-2` | $8 | $10 | $0.20 | $40 |

Web search: $10 per 1,000 searches, plus the results as input tokens. [V: Web search tool]
The smallest prompt that can be cached is 512 tokens on all four. A cache belongs to one
organization and workspace, so each reader's key builds its own. [V: Prompt caching]

**One recommendation turn.** Today's shape is 8 to 14 model calls and 60,000 to 100,000
input tokens (the owner's figure; the spike measured 12 calls and 57,000). Output is taken
as 3,000 to 6,000 tokens, which allows for thinking [I]. With caching, 70% of input is taken
as cache reads and 30% as cache writes [I: from the loop's shape; stage 2 measures it].

Sonnet 5.5, low end, no caching: 60,000 x $2/M = $0.12, plus 3,000 x $10/M = $0.03, total
$0.15. With caching: 42,000 x $0.10/M = $0.004, plus 18,000 x $2.50/M = $0.045, plus $0.03,
total $0.08.

| All agents on | No caching, low to high | With caching, low to high |
|---|---|---|
| Haiku 5.5 | $0.008 to $0.013 | $0.004 to $0.007 |
| Sonnet 5.5 | $0.15 to $0.26 | $0.08 to $0.14 |
| Opus 5.5 | $0.30 to $0.52 | $0.16 to $0.28 |
| Fable 5.2 | $0.60 to $1.04 | $0.31 to $0.55 |

With 30% more input tokens the Sonnet figure with caching becomes $0.09 to $0.17. That is
the "8 to 17 cents" in Settings. Balanced costs a little less than all-Sonnet, since the
Analyst and Explorer are on Haiku. A turn that uses the Explorer adds up to 2 searches
($0.02) and their results as input; the documentation's example grows by about 8,000
tokens for one search. [V: Streaming messages, web search example]

**The eval.** The case set has 35 recommendation steps and 18 other message steps per
repeat. [V: counted from `evals/cases/*.toml` on the eval branch] By the runner's own
constants (57,000 and 1,400 tokens for a recommendation step, 9,000 and 300 otherwise) a
repeat is 2.16M input and 54,000 output tokens and 70 searches.
- Check against Gemini: about $1.70 a repeat, $5.10 for three, under the $6 cap.
- Sonnet 5.5, the runner's uncached method and today's constants: 2.16M x $2 = $4.31, plus
  54,000 x $10/M = $0.54, plus 70 searches = $0.70, total $5.56 a repeat, $16.70 for three.
- The same with 30% more input and three times the output (margins for Claude's tokenizer
  and thinking): 2.80M x $2 = $5.61, plus 163,000 x $10/M = $1.63, plus $0.70, total $7.94
  a repeat, $23.80 for three.
- Sonnet 5.5 with caching and the margins: $0.20 + $2.10 + $1.63 + $0.70 = $4.63 a
  repeat, $13.90 for three.
- Opus 5.5 with caching: $0.39 + $4.20 + $3.26 + $0.70 = $8.55 a repeat, $25.70 for three.
- Haiku 5.5, uncached: $0.28 + $0.08 + $0.70 = $1.06 a repeat, $3.20 for three.

## Appendix C. Anthropic errors and what the reader sees

[V: Claude API errors and Rate limits, unless marked]

| What happened | Signal | Kind | Retry | The reader |
|---|---|---|---|---|
| Key invalid, revoked or expired | 401 `authentication_error` | `key_invalid` | no | fallback with notice where question 1 allows it, else a message; key "not working" |
| Key may not use this | 403 `permission_error` | `key_no_permission` | no | same |
| No credit | the message "Your credit balance is too low..."; 402 `billing_error` exists [status for this case not stated] | `no_credit` | no | same |
| The reader's own spend limit | 400 `invalid_request_error`, message begins "You have reached your specified API usage limits" | `spend_limit` | no | same |
| Tier's monthly cap | 429 with `error.details.error_code = enforced_spend_limit_reached`, no `retry-after` | `spend_limit` | no | same |
| Rate or ramp limit | 429 `rate_limit_error`, usually with `retry-after`; ramp has code `ramp_limit_exceeded` | `rate_limited` | once, if the wait is short | at turn start: fallback with notice. Later: stop with a message |
| Anthropic overloaded | 529 `overloaded_error`, or an error event inside a stream | `provider_busy` | once | stop with a message |
| Anthropic error or timeout | 500 `api_error`, 504 `timeout_error` | `provider_error` | once, unless `x-should-retry` is `false` | stop with a message |
| Web search off in their organization | 400 saying web search is not enabled | (Explorer only) | no | turn continues without search |
| A search failed | 200, with an error object inside the search result | (Explorer only) | no | turn continues |
| Safety refusal | 200, `stop_reason: "refusal"` | `refused` | no | a short reply saying so |

The SDK does not retry an error that arrives inside a stream. [V: Claude API errors]

## Appendix D. Streaming events and stop reasons

[V: Streaming messages, Server tools, Handle tool calls]

| Event | Use here |
|---|---|
| `message_start` | start of a call; carries the first usage numbers |
| `content_block_start` with `tool_use`, in the Librarian's loop | report `("tool", name)`, specialists included |
| `content_block_start` with `tool_use`, inside a specialist | not reported, as with ADK |
| `content_block_start` with `server_tool_use` | the Explorer is searching; not reported |
| `content_block_delta` (`text_delta`, `input_json_delta`, `thinking_delta`, `signature_delta`) | collected by the SDK's final-message helper |
| `message_delta` | stop reason and cumulative usage, search count included |
| `message_stop` | end of the call |
| `ping`, unknown events | ignored |
| `error` | raised by the SDK as an error |

| Stop reason | The loop |
|---|---|
| `tool_use` | run the tools, send one result per call, continue |
| `end_turn` | finished |
| `pause_turn` | send the content back unchanged, a bounded number of times |
| `max_tokens` | Librarian: return what there is. Specialist: error result |
| `refusal` | stop; see appendix C |

## Appendix E. What is reused from the parked key work (PR #157)

[V: `gh pr view 157`, `git diff origin/main...origin/feat/byok`, the branch's design spec]

| Piece | Reuse |
|---|---|
| `user_credentials` table (already on main) | as is, vendor `anthropic`; new columns beside it |
| `core/byok.py`: KMS encrypt and decrypt, lazy client, test seam, typed errors | lifted; add the binding to reader and vendor; rename away from "byok" if wished |
| `api/credentials.py`: status, save, remove; the race handling on first save; 503 when KMS is not configured | lifted; the check call and the vendor change |
| `usage.record_llm_call(..., key_source=...)` | the same one-line change |
| Settings section and its tests | layout and states as a starting point; new copy |
| `infra/10-kms.sh`, the `KMS_KEY_NAME` deploy variable | reused; the script needs a new number (10 to 13 are taken on main) |
| The leak test for the key field | reused and widened |
| The Gemini check call, the ADK key override, key threading through the scouts | not reused |
| Tier flips to `byok` when a row exists | not reused (see approach 6) |
| "Never fall back" | replaced, if question 1 is answered as recommended |

How a key is checked, replaced and removed:
- **Key types (added 2026-12-16).** Anthropic's Console now makes three kinds of key that
  can call Claude: a personal key (linked to the person who made it; the default, and what
  the owner's own key is, with the prefix `sk-ant-usr`), a service account key, and the
  older workspace key (`sk-ant-api`). [V: Developer API keys, "Key types", read
  2026-12-16; the prefixes are from the owner's key and the SDK skill, not from that page]
  All three are accepted. **The check never judges a key by its prefix, except to refuse
  an Admin key.** A key can also carry an expiry date chosen when it was made, after which
  it returns a 401; that is the "key not working" state, and the setup text should suggest
  "Never" or a long expiry.
- **On save.** Refuse an Admin key by its prefix. Then list models with the key: a free
  call that proves the key works and shows whether the preset's models are available to
  it. No paid call is made, so credit is not checked, and Settings says so. A key scoped
  to a whole organization cannot send a message without naming a workspace; the check
  must catch that and ask for a key scoped to one workspace. [V: List Models; Developer
  API keys, "Select a workspace"; the prefix and whether listing models catches the
  organization case are in appendix G]
- **Replacing.** The new key is checked first, then overwrites the old ciphertext in one
  statement.
- **Removing** deletes the row. A turn already running finishes with the key it holds.
  Deleting an account deletes the row.
- **KMS key rotation** by version is safe. The service must never be pointed at a
  different KMS key once rows exist. [V: PR #157 body]
- **Stored beside the ciphertext** (new columns or a small settings table): the last four
  characters as a hint, the preset, on or off, the daily cap, and the key's state
  (working, or not working with a reason and a time).

What its review left open, as far as the PR shows: a key revoked in the middle of a call
gave the generic chat error, not a message about the key (this design's error kinds close
it); the rule never to point the service at a different KMS key; and "seven residuals"
that the PR body mentions but does not list, which could not be read. The PR has no human
review comments. The branch is 78 files and five months behind main, stacked on the
payments PRs, so it should not be merged or rebased.

## Appendix F. Sources

Anthropic documentation, read 2026-12-15 or 16 through the docs tools:
- Web search tool: platform.claude.com/docs/en/agents-and-tools/tool-use/web-search-tool
- Server tools: .../agents-and-tools/tool-use/server-tools
- Handle tool calls: .../agents-and-tools/tool-use/handle-tool-calls
- Structured outputs: .../build-with-claude/structured-outputs
- Streaming messages: .../build-with-claude/streaming
- Prompt caching: .../build-with-claude/prompt-caching
- Pricing: .../about-claude/pricing
- Rate limits: .../api/rate-limits
- Claude API errors: .../api/errors
- Developer API keys: .../manage-claude/api-keys
- List Models: .../api/models/list (summary only)
- API credits for Max, Ultra, and Team plans: .../about-claude/api-credits-for-subscribers
- Set up OpenTelemetry with the Anthropic SDK: .../manage-claude/opentelemetry/sdk
- OpenTelemetry span reference: .../api/opentelemetry/spans
- API and data retention: .../manage-claude/api-and-data-retention (opening only)

Read with a web fetch:
- Claude Code legal and compliance, "Authentication and credential use":
  code.claude.com/docs/en/legal-and-compliance. It says developers "should use API key
  authentication", that Anthropic "does not permit third-party developers to offer
  Claude.ai login", and that customers may manage their own API keys "provided the
  resulting usage is billed to the key owner ... and is not resold or intermediated".
- Supplemental Credit Terms: anthropic.com/legal/credit-terms. "Credits may only be used by
  the holder of the Anthropic account to which the Credits are associated."
- Commercial Terms of Service: anthropic.com/legal/commercial-terms (a summary by the fetch
  tool, not the full text).

SDK: context7 (`/anthropics/anthropic-sdk-python`) for the streaming helper, the error
classes and the retry loop; PyPI for versions, licences and dependencies.

Code: `origin/main` at 07345a7; `origin/feat/193-eval-suite-part1` at 180e4f2;
`origin/feat/byok` at e67e9c0; issues #182, #189, #190, #192, #264 and PR #157. Bug #271. The
installed ADK 2.14.1 source: `flows/llm_flows/prompt/_identity.py`,
`flows/llm_flows/context/_fencing.py`, `agents/run_config.py`.

## Appendix G. Not verified

- (Settled 2026-12-16 by the probe: a request with both web search and JSON output is
  accepted, and the citations are dropped. See approach 3.)
- The HTTP status of a "no credit" response. The message text is documented.
- The prefixes of keys. The owner's personal key begins `sk-ant-usr`; the Admin prefix
  comes from the SDK skill's reference text. No page read here lists prefixes, so the
  check relies on one only to refuse Admin keys.
- Whether a rejected request (bad key, no credit) is free of charge. Assumed.
- The parameter schema ADK gives a specialist tool.
- Whether FastAPI's validation error would echo a submitted key, and whether the SDK's
  debug log hides the key header. Both are treated as leaks until a test shows otherwise.
- Whether the SDK accepts a different key per request on a shared client.
- Whether listing models fails for a key scoped to a whole organization, as sending a
  message does.
- That the SDK's tool runner is a beta helper: this comes from the SDK skill's reference,
  as does the SDK's 10-minute default timeout.
- Anthropic's standard retention period for API data.
- The Commercial Terms in full. No clause was found that forbids or allows giving a key to
  a third-party app.
- How Claude's token counts compare with Gemini's for this prompt, the share of input that
  will be cache reads, and how many output tokens thinking adds. All three are estimates.
- Cloud KMS pricing.
- Whether `mlflow.genai.evaluate` in fact turns MLflow's Anthropic autologging on for this
  adapter. Its source says it would unless disabled; nothing was run.
- (Settled 2026-12-16: bug #271 was confirmed in an eval trace and fixed in PR #274.)
- Whether a model call that is cut off is billed, and what usage the stream has reported
  by then.
- The seven residuals of PR #157's review.
- Parallel writes by tools on this code path.

## Appendix H. The conformance suite

Run against every backend on a scripted fake model, with no network, in CI. It checks:

1. each agent's tool set: names, parameters, required fields, descriptions;
2. each agent's instruction carries the rendered prompt file text; for Claude it is
   exactly that text;
3. a tool sees the reader, conversation and turn ids when called by the Librarian, by a
   sub-agent, in parallel, and from a worker thread;
4. the app note reaches the model this turn and appears in no stored message;
5. history arrives in order (for Claude as user and assistant turns), including a window
   that starts with an assistant message;
6. the event sequence for a scripted turn: the Librarian as the only agent event, the
   specialists as tool events, nothing from inside a specialist;
7. exactly one usage row per model call, sub-agents included, with the right vendor,
   model, key source and conversation; a failing usage write does not fail the turn;
8. the reply is the Librarian's final text, or the "(no response)" placeholder;
9. a model that never stops is cut off at the call ceiling, and the backend's classifier
   names the failure `call_ceiling`. ADK's classifier is the eval's existing class-name
   rule, so ADK passes with the exception it raises today;
10. cancelling the turn stops further model calls;
11. a provider failure carries no secret in its message, `repr` or arguments (a canary
    key). This binds backends that are handed a credential, which ADK is not in this arc;
12. the spans a turn emits produce the expected eval records (appendix A);
13. `close` twice is harmless.

Only two things are pinned from ADK: the prompt file text and the tool declarations.
**(lead)** ADK's framing of a request (appendix K) is not copied. Where behaviour is
otherwise unwritten, for example what a tool exception becomes, the Claude backend's own
tests state it.

## Appendix I. Notes for the Claude loop

A turn, step by step:

1. `plan_turn` resolves the route. For an own-key turn it decrypts the key once.
2. `run_turn` sets the turn context and opens the Claude backend with the request.
3. The adapter builds one client for the turn from the key. Tracing by the SDK is off in
   web chat, and the SDK is never allowed to find a key in the environment.
4. The Librarian's request: the prompt file's text as the system text, the registry's
   tools, the stored history as user and assistant turns, then the note and the reader's
   message. Caching is requested so the prompt, the tools and the growing loop are read
   from cache on later calls.
5. The loop runs as in approach 2. Each call writes a usage row and emits its spans.
6. The reply is the Librarian's final text. `run_turn` stores both messages as today.

What the loop must respect:

- **Thinking.** It cannot be set to disabled on Opus 5.5 or Sonnet 5.5 (Sonnet has a lower
  setting, `between_tools`). Within a turn, each response's content goes back unchanged,
  thinking blocks included; changing them returns a 400. [V: Claude API errors, "Thinking
  cannot be disabled", "Thinking blocks cannot be modified"]
- **Nothing provider-specific crosses a turn.** A new turn starts from stored text, so no
  thinking block or search result is carried over. [I, from the seam's design]
- **No forced tool calls.** `tool_choice` `any` or `tool` returns a 400 on Opus 5.5, Sonnet
  5.5 and Fable 5.2. Use `auto`. [V: Claude API errors, "Forced tool use not supported"]
- **Strict schemas are near their limits here.** A request allows 24 optional parameters
  and 16 union-typed ones across its strict tools. The Librarian's ten function tools have
  19 optional parameters before a pick's optional fields are counted. So version 1 does
  not rely on strict schemas: tool input is checked in our code, and a bad call gets an
  error result. Strict can be tried on the tools that write. [V: Structured outputs,
  "Schema complexity limits"; `mcp/server.py` signatures]
- **Streaming form for every call,** reading the final message, so long calls do not hit
  idle timeouts and tool calls can be reported as they start. [V: Streaming messages;
  Claude API errors, "Long requests"]
- **Tool results.** All results of one step go back in one user message, results first. A
  failed tool still gets a result. [V: Handle tool calls]
- **Parallel calls.** Claude may ask for several tools in one step. Run them together and
  keep each one's context.
- **Paused searches.** If the Explorer's search comes back with `pause_turn`, send the
  content back unchanged with the same tools, a bounded number of times. [V: Server tools]
- **History.** The stored window can begin with an assistant message; the adapter must
  still send a valid message list.
- **Timeouts and retries.** The SDK's defaults are a 10-minute timeout and two retries per
  call. With up to 30 calls a turn that is far beyond the request deadline, so the adapter
  sets its own (appendix C and the ceilings in approach 6). A spend-cap 429 has no
  `retry-after` and keeps failing; never retry it. [V: Claude API errors, "Retries"; Rate
  limits]
- **Caching.** The cache matches a prefix in the order tools, system, messages, and the
  prompt and tools here are constants, so they cache. A 5-minute entry is renewed by each
  read. [V: Prompt caching]

## Appendix J. Rulings after the builder check (lead)

Ruled by the lead engineer on 2026-12-16 after a builder's check of this document. Open to
the owner's correction.

**Order at the endpoint.**
1. Resolve the route. A key that is switched off, marked "not working" or over its daily
   cap counts as no key.
2. Apply the budget check for that route. For a Gemini route: the tier's daily chat limit,
   with its 429 before the stream starts, as today. For an own-key route: the reader's cap
   and the 200 bound.
3. Only then start the stream. `plan_turn` also records whether a fallback would be
   allowed (question 1), so nothing reads the database in mid-stream.

**Fallback lives in `run_turn`,** the one driver the web endpoint and the eval share. A
backend's error carries its kind and whether any tool had started (`tools_ran`). When the
kind is a key failure, `tools_ran` is false and the plan allows a fallback, `run_turn`
marks the key "not working", sends a notice event, opens the Gemini backend with the same
request and carries on. Events already sent stay sent; that is at most the Librarian's
agent event, and whether its repeat is suppressed is the builder's choice. In every other
case the turn ends with an error event that carries the kind. The eval's route allows no
fallback, so an eval turn that fails stays failed.

**Counting own-key turns.** No record exists today for every attempted turn: messages are
stored only after a successful reply, and usage rows carry the conversation but not the
turn. [V: `chat/turn.py`, `db/models.py`] The smallest record that does the job is a
nullable `turn_id` on usage rows, filled from the turn context when a row is written, for
both providers. The count for the cap and for the bound:

```sql
SELECT count(DISTINCT turn_id) FROM usage
WHERE user_id = :reader AND key_source = 'reader'
  AND created_at >= :start_of_utc_day
```

- A turn counts as soon as one of its model calls has returned, whether or not the turn
  finished.
- A reader who retries a failing turn ten times: if each attempt fails part-way, ten turns
  are counted. If the key is rejected on the first request, none is counted and nothing
  was spent; the key is then "not working", so the other nine are ordinary free turns.
- Residual: a call cut off before it returns writes no row, so a turn cancelled during its
  first call is not counted. No tool has run by then, so Shelfwright has spent nothing. The
  adapter should still write a row for a cut-off call from the usage the stream reported.
- The free limit keeps counting stored reader messages, less those whose reply the reader's
  key paid for (the message columns below).

**Stage 1 and errors.** Stage 1 wraps nothing on the ADK side. ADK raises what it raises
today, `sse_turn` logs what it logs today, and the eval's ceiling detection by class name
(`LlmCallsLimitExceededError`) keeps working. [V: eval branch `evals/runner.py`] The typed
error binds backends added later. Every "no behaviour change" in this document means this.
In the conformance suite each backend supplies a classifier from an exception to a kind:
ADK's is the eval's class-name rule, Claude's reads the kind from the typed error.

**The tool registry in stage 1** is a second list beside `agents/services.py`, which does
not change. The test that compares the registry with ADK's declarations keeps them in
step. ADK reading its tools from the registry is its own PR, after the comparison (stage 3)
at the earliest, proven by the declaration snapshot not changing.

**Routes.** In stage 1 a Gemini route holds the provider and whose key pays, nothing more.
Gemini's model per agent stays in the environment, read when the mesh is built, as today;
nothing changes the environment per turn. `run_turn` keeps its `open_conversation`
argument.
- Web: `plan_turn(user_id)` builds the route from the database, and the endpoint's opener
  picks the backend from it.
- Eval: the runner builds a route from its configuration (`backend = "claude"`, a model per
  agent, the key from the environment) and hands it to `plan_turn`. Its cloned readers
  need no key row.

**Ceilings in the comparison.** Web chat on Gemini has no turn timeout and no call ceiling
of its own: ADK's default is 500 calls per run. The eval sets 60 calls per agent run and
300 seconds for itself. [V: eval branch `evals/configs/baseline.toml`; ADK `run_config.py`]
The eval runs Claude with ceilings matched to the Gemini eval run, so neither side fails on
a limit the other lacks, and reports separately how many Claude turns would have passed
the product ceilings (30 calls, 240 seconds, the token ceilings). The eval's ceiling
detection learns the Claude error kind in stage 2.

**Tracing in the eval.** `configure_tracing` turns MLflow's Anthropic autologging off
explicitly, as it does for Gemini. The SDK's own spans stay off, and its content capture is
pinned to metadata only in case a span appears anyway. Two refusals, not reminders:
- before any paid call, one call through a stub transport must produce exactly one model
  span and no span carrying message content from the SDK, or the run does not start;
- a case whose trace shows either one stops the run under the existing stop rules.

In the installed MLflow 3.18.1, `evaluate()` turns tracing on for every flavour it
supports unless that flavour was explicitly disabled, and an Anthropic flavour exists.
[V: read in `mlflow/models/evaluation/utils/trace.py` and `mlflow/anthropic/`; not run]
Whether it then produces duplicate spans for this adapter is for stage 2 to check.

**Columns.** All nullable, all in stage 4's migration. Stage 2 needs none: the eval prices
from spans.

| Table | Column | Holds |
|---|---|---|
| `usage` | `turn_id` | the turn a model call belongs to |
| `usage` | `cache_read_input_tokens`, `cache_write_input_tokens`, `search_requests` | what pricing a Claude call needs |
| `messages` | `provider` | `gemini` or `anthropic`; empty reads as Gemini |
| `messages` | `model` | the Librarian's model, or the preset |
| `messages` | `key_source` | `app` or `reader` |
| `messages` | `fallback_reason` | the error kind, when the reply came from a fallback |

- `usage` already names the provider in its `vendor` column, so no provider column is
  added there. [V: `db/models.py`]
- `key_source` says who paid. `app`: any key Shelfwright or its operator supplies, so eval
  runs and stage 4 turns on the owner's key are `app` with vendor `anthropic` and never
  count toward a reader's bound. `reader`: a reader's own key.
- `byok` is left to the parked Gemini work. The `byok` tier is decided by a
  `user_credentials` row with vendor `gemini`, not by this column, so a Claude key cannot
  set off its tenfold budgets. [V: `core/tiers.py`]

## Appendix K. What each model receives

The prompt files are the same for both providers. The requests are not. **(lead)** The
Claude adapter sends clean input and does not copy ADK's framing, so the stage 3
comparison is "model plus framing", and its report names every row below.

| | Gemini through ADK today | Claude adapter |
|---|---|---|
| System text | the prompt file plus a line ADK adds to every agent: "You are an agent. Your internal name is ... The description about you is ..." [V: ADK `prompt/_identity.py`] | the prompt file only |
| The Librarian's earlier replies | user-role blocks: "For context: below is a transcript of what another agent did ... [librarian] said:" (bug #271) [V: `agents/runtime.py`, ADK `context/_fencing.py`; not yet seen in a trace] | assistant turns |
| The Analyst's structured answer | a set-model-response tool that ADK adds [V: eval trace fixture] | JSON output, no extra tool |
| Tool declarations | built by ADK from the signatures | built by the registry from the same signatures |
| The Explorer's search | Google Search | Anthropic web search |
| Thinking | the model's default | cannot be switched off on Opus 5.5 or Sonnet 5.5 |

Fixing #271 changes what Gemini sees on every multi-turn case, so it waits for the
baseline. Fixed and measured before the comparison, it removes the largest difference.
Recommended order: baseline, #271, comparison.
