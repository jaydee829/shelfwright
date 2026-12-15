# Grounded scouts: enforced JSON schema with Google Search (GH #193 part B, project 1)

Short design, approved by the owner on 2026-12-15.

## Intent
Catalog data feeds every recommendation. The grounded scouts are meant to research a book on the web and return structured facts. Today they ask for JSON in the prompt, with no enforced schema, and on `gemini-3.5-flash-lite` they skip the search.
- **Evidence:** a trial on 2026-12-14 (25 audiobook editions) sent 25 grounded calls from `DirectKnowledgeScout`. 0 searched: no grounding record, about 117 input tokens a call. The answers come from model memory: right for well-known books, unreliable for indie and Audible-exclusive titles. See the #193 comment of 2026-12-14.
- **Owner goal:** better-quality results for the reader. Gemini 3+ documents an enforced JSON schema together with the Google Search tool, so the owner wants "JSON plus search".

## Goals
- Grounded scouts actually search when the answer needs the web, and return schema-valid JSON.
- Measure search firing, accuracy, JSON validity and cost before switching anything.

## Non-goals
- **The ADK Explorer.** ADK on the Gemini API refuses `output_schema` together with built-in tools (`adk/models/_capabilities.py`). It stays on prompt-JSON until project 2 looks at agent schemas, or a newer ADK.
- **Collapsing the discriminators' research/decide split (ADR-080).** A separate step, after this trial shows schema plus search is reliable.
- **Changing the pinned model.** It stays `gemini-3.5-flash-lite`.

## Anti-goals
- Answers that look structured but still come from memory. A schema-valid answer with no search record is not a success for a fact that needs the web.
- Untracked search spend. Searches are billed per query on Gemini 3+, and the `gemini_search_queries` alert watches them.

## Approaches considered
1. **Prompt-JSON (today).** The JSON shape is requested in the prompt text, with search enabled. Rejected: search does not fire.
2. **Enforced schema plus search** (`response_mime_type="application/json"` + `response_json_schema`, with the `google_search` tool). The likely winner.
3. **Enforced schema plus search plus an exact-search instruction.** The prompt names the query to run first, as the discriminators' research prompts do (59-64% firing on 2.5-era tests). Useful if (2) still skips searches.

The trial picks between (2) and (3). If neither fires reliably, the fallback is the two-call shape: a line-format research call, then an ungrounded schema extraction.

## Decided
- **Trial first** (paid, owner-approved).
  - Same inputs for all three variants:
    - about 20 audiobook editions for narrators and length: the 2026-12-14 trial set, which includes the 7 that were missing data and Audible exclusives;
    - about 10 works for tropes.
  - Measured per variant:
    - search fired and number of searches;
    - sources;
    - JSON valid;
    - narrator and length agreement with Hardcover and stored data;
    - tropes compared with stored approved tropes;
    - tokens.
  - Size: about 90 calls, about 150-250 searches; at most about $3 if December's free allowance is used up.
  - It runs read-only against prod (selection), like the 2026-12-14 trial. Its report goes in the scratchpad and is summarized on #193.
- **Rollout, after the owner sees the trial.** The winner goes to `DirectKnowledgeScout`, `LLMTropeScout` and the `web_identify` extraction step, through one helper in `scouts/grounded_llm.py`. The helper builds the schema config and refuses a "found" answer without a search record where the caller requires evidence.
- **Schemas** are pydantic models, so they also validate the parsed answer.
- **Tests** at each call site: the request carries the schema and the tool, the search record is checked, and the existing JSON fallbacks still parse.

## Left to the builder
- The exact schema fields per scout (mirror today's prompt fields).
- Whether google-genai 2.34 sends `response_json_schema` or `response_schema` for this model. Check what the API accepts in the trial.
- Retry behaviour when the schema answer is empty.

## Amendment, 2026-12-15 (owner decisions after the trials)
- **Finding:** the model was searching all along. Gemini 3+ leaves searches it does not cite out of `groundingMetadata`, so "0 searched" was a reporting gap (#193 comments 7722620542 and 7734090474).
- **Variant:** enforced schema plus search, without the exact-search line. Answers were the same in every variant.
- **Transport:** the scouts' Gemini provider moves from `generateContent` to the **Interactions API**. It reports each search as a step and gives a per-call count, Google recommends it for new work, and its shape is close to OpenAI's Responses API, which keeps later providers (#190, #191) similar. `generateContent` stays behind a setting as the rollback path during rollout.
- **Evidence rule:** kept, on the Interactions search record: an audiobook answer with no search is not used.
- **Pages read** cannot be recovered from Gemini under a schema. The answer record keeps an optional list of sources that other providers can fill; no scout may depend on it.
- **Still unproven:** that the listed searches equal the billed searches. Only the billing SKU settles it.
- **Parity trial** (about 30 calls, owner-approved) before rollout.
