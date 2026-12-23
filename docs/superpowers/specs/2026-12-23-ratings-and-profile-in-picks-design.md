# Ratings and the Analysis profile in the Librarian's picks (GH #258)

Design. Status: draft for owner approval (2026-12-23). Nothing is built, and nothing here changes
the app. Items marked **(owner)** were decided by the owner earlier and are not reopened. Items
marked **(call)** are the author's choices; correct any of them.

Evidence markers: **[V `path:line`]** means read in the code at that place on `origin/main`
(bfa3366), or on the eval branch `feat/193-eval-part2` (8f41b7d, draft PR #290) where it says so.
**[M]** means measured from the eval's three baseline runs of 2026-12-17 (counts only; the numbers
come from the trace analysis done for #260). **[I]** means inference, not checked by running
anything. Apart from those trace counts, nothing was run for this document: no model call and no
database query.

Words used here:
- A **trope** is a recurring story element such as "Found Family". The catalog links each book to
  several, each with a relevance score and, when the enrichment found evidence, a justification.
- A **style tag** is one word from an approved list that describes how a book is written, such as
  "Fast-Paced" or "Dry".
- The **Librarian** is the chat agent the reader talks to. The **Analyst** is a helper agent the
  Librarian calls to turn a request into search targets. The **Critic** is a helper that ranks
  candidates.
- The **eval suite** runs scripted conversations with made-up readers (**personas**) and scores
  the results (#193). A **code scorer** is a check done by code on what happened in a run. A
  **judge** is a model asked a yes-or-no question about a run; its answers count only once they
  agree with the owner's own labels.

## Questions for the owner

1. **Which rating-aware signal?**
   Three options are in "Choice 1".
   **Recommended: option A.** Each book the reader has read votes for its tropes with a weight set
   by its rating: more for 4 and 5 stars, less for 1 and 2, the same as today for 3 stars and for
   unrated books. Tropes on two or more of the reader's books are listed before tropes on a single
   book. Tropes found mostly on low-rated books are listed separately. For a reader who rates
   nothing, or gives every book the same rating of 3 or more, that ordering rule is the only
   difference from today.

2. **May a low rating ever hide a book?**
   **Recommended: no, not in this change.** Low-rated tropes steer what the Analyst asks the search
   for. They are never turned into exclusions, so no book is dropped because of a rating. Hiding
   books for a lasting dislike is #268, where the reader can see and edit the list.

3. **Should "Not for me" taps and To Read saves count as ratings?**
   A reader who rates nothing still gives these signals.
   **Recommended: not yet.** Measure ratings alone first, so the eval compares one change. If the
   gain is real, taps are the next step, and the first one to help readers who never rate.

4. **Should the chat's style profile be the same data the Analysis page shows?**
   **Recommended: yes**, read from the same per-book style tags through the same functions, over
   all the reader's tagged books, not weighted by rating. It is passed as words (the reader's most
   common tag in each style field), not as the radar's numbers. Reason: the reader can open
   Analysis and see what the Librarian was told.

5. **What result adopts it?**
   **Recommended:** against a fresh baseline with the same cases, 3 repeats:
   - the new "rated low" cases pass more often, beyond noise (code-checked);
   - hold-out closeness is not lower beyond noise, and no code scorer is worse beyond noise;
   - persona overlap does not rise (it is already almost zero, so it can only guard);
   - cost and seconds per step are within noise;
   - the `customized` judge is read as supporting evidence only, until the owner's labels reach
     the 80% agreement bar.

6. **Must the reader see this profile before it is used?**
   **Recommended: not for this change**, because nothing is hidden and the style half already
   matches the Analysis page. It becomes a must before any later change that pushes books down or
   out because of ratings.

## Intent and why

A reader who reads a lot of one kind of book is not always a reader who likes it. Someone may read
twelve romantasy books for a book club and rate them two stars, and love the ten quiet mysteries
they rated five. Today the Analyst is told that reader "prefers" romantasy tropes, because the
preference tool counts books read and ignores the stars.

The Analysis page already works out a second picture of the reader: their genres and how the books
they read are written. No chat agent sees it.

The owner's goal for this milestone is "truly customized recommendations" (#193). This change
makes the Analyst's picture of the reader reflect what they liked, and adds how they like books to
be written.

How big the gap is in practice: ratings are sparse. In the eval's hold-out work, one of the two
consenting real readers had no rated book at all, and the other had rated fewer than one book in
ten (#193, 2026-12-17, counts only). So the design must still give a full answer for a reader
with no ratings. That shaped every choice below.

## How preferences are computed today

1. **The Librarian decides whether to call the Analyst.** The Analyst is a tool of the Librarian
   [V `src/agentic_librarian/agents/services.py:246`]. The instruction asks for it on every
   recommendation [V `src/agentic_librarian/agents/prompt_files/librarian.md:28`]. In the baseline
   the Analyst ran 123 times over 183 message steps, 126 of them recommendations [M].
2. **The Analyst has one tool**, `get_user_trope_preferences` [V `agents/services.py:126`], and is
   told to "use the 'get_user_trope_preferences' tool to understand the user's historical taste"
   [V `agents/prompt_files/analyst.md:12`]. The tool was called 118 times across those 123 runs
   [M].
3. **The tool** [V `src/agentic_librarian/mcp/server.py:1643-1701`] runs four counts in one
   database session:
   - for each trope, how many different books the reader has read that carry it. Only approved
     tropes and only links with a justification count [V `mcp/server.py:1659-1673`];
   - how many different books the reader has read [V `mcp/server.py:1675-1681`];
   - the same two numbers for the whole catalog [V `mcp/server.py:1685-1699`].
4. **The ranking** is by "lift": the share of the reader's books with the trope, divided by the
   share of catalog books with it [V `mcp/server.py:1625-1640`]. A trope every reader has ranks
   low. A trope this reader has unusually often ranks high.
5. **What it ignores.** `reading_history.user_rating` (1 to 5, or empty) [V
   `src/agentic_librarian/db/models.py:270`] is not read anywhere in the tool. A one-star book
   counts the same as a five-star one. There is also no minimum count: a trope on a single book
   that is rare in the catalog can outrank a trope on forty books [I, from the formula].
6. **What the Analyst sees:** a list of up to 20 trope names. No counts, no ratings, no genres, no
   styles.
7. **What reaches the Librarian:** the Analyst's answer, three lists: `tropes`, `styles` and
   `session_constraints` [V `agents/schemas.py:8-15`]. The Librarian copies what it chooses from
   them into the candidate search [V `librarian.md:30-33`]. In one baseline trace of a made-up
   reader, the Analyst returned five tropes and five styles, and the Librarian searched with three
   of the tropes and no styles [M].

The only places a rating reaches an agent today are per book: `check_reading_history` returns the
rating of one book [V `mcp/server.py:570`], and a re-read candidate carries its rating [V
`agents/candidates.py:121`].

## What the Analysis page computes that chat does not use

`GET /api/analysis` [V `src/agentic_librarian/api/analysis.py:46-135`] loads the reader's whole
history and returns:

| Part | How it is computed | Usable from a tool as it is? |
|---|---|---|
| Genres, moods | Count per history row, top 10 [V `api/analysis.py:91-94`] | No: the loop is inside the route. It needs lifting into a shared function (about ten lines). |
| Signature tropes | Raw count per history row, all approved links [V `api/analysis.py:95-97`] | Not wanted: the chat's lift ranking is better (#257 says so). |
| Style radar | Mean position on eight scales (pace, density, depth and so on) over the reader's style-tagged books [V `api/analysis_style.py:31-39`] | Yes: `aggregate_radar` is a pure function. |
| Style cloud | Count of each style tag in the "cloud" fields, top 20 [V `api/analysis_style.py:120-127`] | Yes: `aggregate_cloud` is a pure function. |
| Per-book style tags | `work_style_tags`, `names_by_field`, `radar_axis_scores`, `cloud_tag_names` [V `src/agentic_librarian/style_vocab/reads.py:138-195`] | Yes: they take a session and book ids, write nothing and call no model. |
| Average rating, formats, authors, narrators | Counts in the route [V `api/analysis.py:69-131`] | Not needed here (narrators are #199). |

Three things to know before reusing it:
- **The route itself cannot be the tool.** It is a web endpoint that needs a signed-in user object
  and loads every history row with its authors, tropes and narrators [V `api/analysis.py:47-67`].
  The tool should call the small functions above with its own, lighter queries.
- **The page counts a re-read twice** (it loops over history rows). The chat tool counts each book
  once. The shared function should count each book once; the page's numbers stay as they are until
  #257 decides.
- **The radar is a mean.** A reader who loves both slow and fast books gets a middle value that
  describes neither. Passing that number to an agent as a "preference" would send the search to
  the middle. See choice 3.

## Goals

1. A book the reader rated low no longer counts as evidence that they like its tropes.
2. A book the reader rated high counts for more than one they did not rate.
3. A reader with no ratings, or with the same rating of 3 or more on everything, gets today's
   trope ranking with one difference: tropes on a single book come after the rest.
4. The Analyst is told the reader's main genres and the style tags most of their books share.
5. The Librarian's instruction does not grow (#259 wants it shorter).
6. The eval can switch the change on and off on the same code.

## Non-goals

- Hiding or pushing down books because of ratings (question 2).
- "Not for me" taps and To Read saves as signals (question 3).
- Standing preferences across conversations (#268), narrator and audiobook taste (#199), and how
  the Analysis page ranks tropes (#257). See "Out of scope".
- Changing how the search scores candidates. Ratings change what the Analyst asks for, not how the
  search ranks.
- The command-line Claude backend, which lists the Analyst's tool by name [V
  `src/agentic_librarian/agents/backends/claude.py:81`]. It keeps the old tool.

## Anti-goals (a failure even if it works)

- A reader who has rated nothing gets a trope ranking that differs from today's in any way other
  than single-book tropes moving down.
- A book is hidden or dropped because of a rating.
- One low rating turns a trope into something the reader "avoids".
- The reader's own request loses to their profile ("a cozy fantasy, please" answered with their
  usual thrillers).
- Book titles from the reader's history are sent in the profile.
- The Librarian's instruction gets longer.

## Constraints on the design

- **(owner)** Each item of #84 is measured against the eval baseline on its own (#84, 2026-12-15).
- **(owner)** Judge results are provisional until the owner's labels reach 80% agreement.
- No new dependency. Everything here is counting and division.
- The data model: tropes have embeddings; books do not [V `db/models.py:196`,
  `db/models.py:98-117`]. Style comes from tags only, and an untagged book has no style [V
  `style_vocab/reads.py:3-9`].
- Tool functions are plain Python run in a worker thread, each opening its own database session
  [V `agents/services.py:39-53`]. No session may be open during a model or embedding call
  (ADR-059). This tool makes neither.
- Repo rules (`CLAUDE.md`): assert every side effect; warnings are errors; app models never run on
  sqlite, so query tests are `db_integration` tests that run in CI.

## Approaches

### Choice 1: the rating-aware signal

"The reader's rating of a book" below means the rating on their latest rated read of it. A book
read twice counts once, as today.

**Option A: rating-weighted lift, with multi-book tropes first and a separate "rated low" list
(recommended).**
- Each book votes for its tropes with a weight: 5 stars 2.0, 4 stars 1.5, 3 stars or unrated 1.0,
  2 stars 0.25, 1 star 0. (Starting values; see "Left to the builder".)
- A trope's share is the weight of the reader's books carrying it, divided by the weight of all
  their books. Lift is that share divided by the catalog share, as today.
- **Favourites** are ordered in two groups: tropes on two or more of the reader's books first,
  then tropes on a single book. Inside each group the order is by lift. Today a trope on one book
  that happens to be rare in the catalog can top the list; a five-star weight would make that
  worse, so the grouping comes with the weights.
- A trope is **rated low** when it is on at least two books rated 1 or 2, and on more low-rated
  books than books rated 4 or 5. Such a trope is taken out of the favourites. So is any trope
  whose books were all rated low.
- A reader who rated every book 1 or 2 therefore has no favourites, only a rated-low list and
  their genres.

**Option B: liked against disliked.** Use rated books only. Favourites are tropes more common
among books rated 4 or 5 than among books rated 1 or 2; the reverse are dislikes.

**Option C: a taste vector.** Average the embeddings of the tropes on liked books into one vector,
do the same for disliked books, and rank candidates by closeness to one and distance from the
other.

What each does for three kinds of reader:

| Reader | A: weighted lift | B: liked against disliked | C: taste vector |
|---|---|---|---|
| Rates nothing | Today's ranking (all weights are 1), with single-book tropes moved below the rest. | No signal at all; must fall back to today's tool. | No liked set; must fall back. |
| Rates everything 5 | The same as rating nothing: equal weights cancel out. | No disliked set, so no contrast; falls back to counting liked books, which is today's ranking. | One vector over everything they read. |
| Has ten books | Mostly single-book tropes, listed with their count of 1 and marked as a thin history; genres carry more of the picture. | Usually nothing: too few rated books on each side. | A vector from a handful of tropes, unstable. |

Why A:
- It is the only option that gives a full answer, with no fallback path, to a reader who does not
  rate. That is most of the evidence we have.
- It uses every book. B throws away unrated books, usually the majority.
- A person can check it by hand, and a unit test can state it. C cannot be read by the owner, the
  reader or the eval's judge.
- C averages unlike things. A reader who loves cozy mysteries and grimdark fantasy gets a point
  between them that is close to neither. The catalog has been burned by "near in embedding space"
  before (#70).
- C would change how the search ranks, which is a second change measured at the same time.

What A does not do: it cannot find a dislike from one bad book, and it says nothing new about a
reader who rates nothing. Both are intended.

**A worked example, with a made-up reader.** Dana has read 40 books. Twelve are romantasy for a
book club, each rated 2. Ten are quiet mysteries, each rated 5. Eighteen are unrated. "Enemies to
Lovers" is on ten of the romantasy books. "Amateur Sleuth" is on eight of the mysteries. Take a
catalog of 1,000 analysed books, with "Enemies to Lovers" on 50 and "Amateur Sleuth" on 40.

| | Enemies to Lovers | Amateur Sleuth |
|---|---|---|
| Today: share of Dana's books | 10 of 40 = 0.25 | 8 of 40 = 0.20 |
| Today: lift | 0.25 / 0.051 = 4.9 | 0.20 / 0.041 = 4.9 |
| Option A: weighted share | 2.5 of 41 = 0.06 | 16 of 41 = 0.39 |
| Option A: lift | 1.2 | 9.5 |
| Option A: list | rated low (10 low-rated books, 0 liked) | favourite |

Today the Analyst is told Dana prefers both about equally. With option A it is told she likes
"Amateur Sleuth" and has rated "Enemies to Lovers" books low. (41 is the total weight:
12 x 0.25 + 10 x 2.0 + 18 x 1.0.)

### Choice 2: how low ratings are used

- **a. Steer only (recommended, question 2).** The Analyst sees the rated-low list and does not
  choose those tropes as targets. It never puts them into `session_constraints`, which the search
  treats as exclusions. A book carrying such a trope can still be found and picked if it matches
  the request.
- **b. Push down.** The search ranks books carrying a rated-low trope below the others. This needs
  a new "demote only" input to the search, and it changes ranking for reasons the reader cannot
  see.
- **c. Exclude.** Treat rated-low tropes as constraints. Two low ratings would then remove a kind
  of book for good, silently. That is #268's subject, with a list the reader can edit.

**Recommended: a.** It is the smallest change that fixes the fault in the example, and it cannot
hide a book. If the eval shows rated-low kinds still being picked, b is the next slice, after the
reader can see the list.

### Choice 3: how the style profile is passed

**Which agent reads it: the Analyst.** It already owns "the reader's taste", already calls one
taste tool, and already writes the `styles` targets as exact approved tags. The Librarian's
instruction and tools do not change. The Critic is not given the profile in this change.

**One tool, not two (call).** With the switch on, the Analyst gets a new tool,
`get_reader_profile`, in place of `get_user_trope_preferences`. One tool means one call and one
extra model round trip, as today. A second tool beside the old one would cost a round trip on
some turns and be skipped on others.

**Its output.** Names and counts only. No titles, no authors, no dates. A made-up example is in
Appendix A. In outline:

- `books_read`, `books_rated`, and `basis`: `"thin"` when the reader has fewer than fifteen books;
  otherwise `"ratings"` when at least five books are rated, and `"reads_only"` when fewer are.
- `favourite_tropes`: up to 15, each with the number of the reader's books it is on and how many
  of those were liked (4 or 5) and rated low (1 or 2). Ordered as in choice 1, so the Analyst can
  see when a trope rests on one book.
- `rated_low_tropes`: up to 5, with the same counts.
- `genres`: up to 6, with book counts. This is the part that still says something for a reader
  with ten books.
- `style`: for each style scale (pacing, prose density, humor and so on), the reader's most common
  tag, but only when at least half of their tagged books with a tag in that field carry it and at
  least five books do. Then up to 8 of their most common other style tags, from the same count the
  style cloud uses. Every name is an approved tag spelled exactly, so the Analyst can pass it
  straight to the search.

**Why words and not the radar's numbers.** A radar value of 0.5 on pace can mean "always
medium-paced" or "half slow, half fast". Only the first is a preference. "Most common tag, if at
least half the books share it" tells the two apart, and the result is a tag the search matches
exactly. It is computed from the same per-book tags the page reads [V
`style_vocab/reads.py:138`], so the page and the chat cannot disagree about the data, only about
how it is summed up.

**Size.** At most about 2,000 characters, enforced in code. That is roughly 500 tokens, against
roughly 130 for today's 20 names [I, at four characters a token]. It is read once per Analyst run,
by the Analyst's model, at $0.25 per million input tokens: about $0.0001 a run, under 1% of the
$0.0165 a message step costs today [I, from `evals/prices.toml` on the eval branch and #193's
figures]. The Librarian never receives it.

### Choice 4: which rule lives where

| Rule | Where | Why there |
|---|---|---|
| The weights; latest rating wins; a book counts once | Tool (code) | Arithmetic. Testable; must be the same for every provider. |
| Multi-book tropes first; what "rated low" means | Tool | A model would apply it differently each time. |
| Only approved tropes, only justified links | Tool | As today. |
| No titles in the output; the size cap; the caps on each list | Tool | Privacy and cost must not depend on wording. |
| `basis` (ratings, reads only, thin) | Tool | A fact about the data. |
| What each field means | Tool description | The model reads it with the tool, and it travels with the tool to any backend. |
| The reader's request beats the profile | Analyst instruction | Judgement: how much of the profile fits this request. |
| Use the profile to fill what the request leaves open | Analyst instruction | Judgement. |
| Rated-low tropes are never constraints | Analyst instruction, and counted by the eval | The instruction asks, and no code turns the list into exclusions. The eval counts exclusions sent on cases where the reader stated none. |
| Anything about ratings or profiles | **Not** the Librarian's instruction | #259. |

## Prompt changes

With the switch off, no prompt text changes and the agents are built exactly as today.

With it on:
1. **A new prompt file, `agents/prompt_files/analyst_profile.md`, version 1**, pinned in
   `manifest.json` and added to `chat_prompt_versions()` so eval runs record it. It is the current
   Analyst text with the line about the tool replaced by about 900 characters. Proposed text in
   Appendix B.
2. **The tool's description** (its docstring), about 500 characters, explaining the fields.
3. **No change** to `librarian.md`, `critic.md`, `explorer.md` or any other tool's description.

When the change is adopted, the new text becomes `analyst.md` version 2 and the old tool leaves
the Analyst.

## Failure behaviour

In every case the turn completes.

| Situation | What happens |
|---|---|
| Switch off | The Analyst is built with today's tool and text. Nothing new runs. |
| Reader has no history | Empty lists, `basis` "thin". The Analyst works from the request, as today. |
| Reader has history but no ratings | Favourites are today's ranking with single-book tropes last; `rated_low_tropes` empty; `basis` "reads_only". |
| Every book rated 1 or 2 | No favourites; tropes on two or more of the books are in `rated_low_tropes`; genres as usual. No division by a zero total. |
| No book is style-tagged | `style` is empty. |
| A rating outside 1 to 5 in an old row | Treated as unrated. (The importer already stores Goodreads' 0 as empty [V `src/agentic_librarian/imports/parsing.py:230-235`].) |
| The query fails | The tool returns a short error result, as other tools do; the Analyst answers from the request. Logged without reader text. |
| The Librarian does not call the Analyst | Nothing reaches the turn, as today. Counted in the eval. |
| The Analyst does not call the tool | As today (about 5 of 123 runs [M]). |

## Testing

TDD, unit tests first. The realistic ways this goes wrong, and the test for each:

**The ranking, as a pure function (no database):**
- *A default weight shifts every reader.* For generated histories with no ratings, the new order
  is `_lift_ranked`'s order with single-book tropes moved after the others and nothing else
  changed. Parametrised over several histories, not one.
- *Equal ratings are not neutral.* The same history with every book rated 5, then 4, then 3, gives
  the same order as with no ratings.
- *Division by zero.* Every book rated 1 (total weight 0); a reader with two books; a reader with
  none.
- *One bad book brands a trope.* A trope on one low-rated book is not "rated low". A trope on three
  low-rated and four liked books is not "rated low".
- *A low-rated trope stays a favourite.* Dana's example: "Enemies to Lovers" is in the rated-low
  list and absent from favourites; "Amateur Sleuth" is first.
- *A rare one-off outranks real favourites.* A trope on one five-star book that is rare in the
  catalog ranks below every trope on two or more books. With ten books the result is `basis`
  "thin", single-book tropes show a count of 1, and genres are filled.
- *A re-read counts twice, or an old rating wins.* A book read twice with ratings 2 then 5 counts
  once, as liked.
- *Bad ratings.* 0, 6 and empty are unrated.
- *Unstable order.* Ties break by count, then name; the same input gives the same output.

**The style part, as a pure function:**
- An untagged book adds nothing. A field is reported only at half or more and five books or more.
  A reader split evenly between "Slow-Burn" and "Fast-Paced" gets no pacing entry.
- Every style name returned is an approved tag spelled as the vocabulary spells it.

**The tool:**
- The output never contains a title or an author name, and stays under the size cap for a reader
  with 1,000 books.
- It makes no embedding or model call (the embedding function is patched to raise).
- It refuses to run with no reader in context, like every reader-scoped tool.
- `db_integration` (CI): three seeded readers; the real queries; every field asserted; one reader's
  ratings never appear in another's profile (added to `test_user_isolation.py`).

**The agents:**
- Switch off: the pinned snapshot of every agent and tool declaration is unchanged, and the
  Analyst's instruction hash is unchanged (`test_adk_mesh_declarations.py` already asserts both).
- Switch on: the Analyst has exactly one tool, the new one, and the new prompt version. The tool
  registry that the planned Claude backend reads [V `agents/tool_registry.py:104`] describes the
  switched-on Analyst too, or its drift test fails.

No test here calls a model. The comparison below is the only paid step, and it runs after the code
has been reviewed.

## How the eval would show a gain

The eval's parts, and what each can show:

- **New "rated low" cases (code-checked, the main evidence).** A new persona like Dana: most-read
  kind rated low, a smaller kind rated high. Cases ask an open question ("what should I read
  next?", "three for the weekend") and require that no pick carries the low-rated kind, using the
  case format's existing `must_not_have_genres` and `must_not_have_tropes`. Today's Analyst is told
  this reader prefers the kind she rated low, so the baseline should fail these often.
- **Three "no harm" personas.** One who rates nothing, one who rates everything 5, one with ten
  books. Their cases must not get worse. Their tool output is also checked in unit tests against
  today's ranking, which is the stronger guarantee.
- **The hold-out grader (code-checked).** It hides a reader's ten most recent well-rated books and
  asks whether they, or books sharing their tropes, come back. Weighting liked books should raise
  "closeness". There are five hold-out cases, so only a large change will show; the new persona
  gets a hold-out case too.
- **Persona sensitivity.** Measured as overlap: how many books two different personas get for the
  same request. The first baseline measured 0.005 over 84 pairs (#193), which is almost none. It
  cannot improve. It is a guard: it must not rise.
- **The `customized` judge.** It asks whether the picks fit this reader's profile, and its rubric
  already counts picks that "resemble the kind of book the reader rated low" against a yes [V eval
  branch `evals/rubrics/customized.v1.toml`]. It should rise.
  **Caveat:** judge results are unchecked until the owner finishes labelling and agreement reaches
  80%. Until then a rise is a hint, not a result.
- **No code scorer worse.** All existing scorers, read with the comparison's intervals. The ones
  most at risk: `tools_expected` (a renamed tool), `why_grounded` (reasons citing tropes), and
  `constraints_to_search` (a rated-low trope wrongly sent as an exclusion would show up here and in
  a new count of exclusions on cases where the reader stated none).
- **Cost and speed.** `cost_usd_per_step` and `seconds_per_step` within noise. The tool today takes
  0.08 s on average [M]; the new one does a little more work in the same session [I].
- **Two mechanism counts, read from the traces:** how often the Analyst called the new tool, and
  how often a candidate search carried style targets. If these do not move, no quality change can
  be credited to the profile.

**The candidate configuration** is one switch on top of the baseline, like the two candidates
already compared (Appendix C). The eval needs three small additions, on top of PR #290:
`CHAT_READER_PROFILE` in the list of settings a configuration may carry [V eval branch
`src/agentic_librarian/evals/constants.py`] and in the list of chat switches [V eval branch
`src/agentic_librarian/evals/config.py`]; `get_reader_profile` in the tool names a case may use
[V `src/agentic_librarian/evals/cases.py:40`]; and the new personas and cases.

New personas and cases change what is measured, so the old baseline cannot be reused: both arms
run fresh, about $3 each at the last runs' prices plus the new cases, under the $15 budget for
one comparison [I, from #193's run costs].

## Rollout

1. PR #290 (eval part 2) merges first; this work builds on its switches and comparison.
2. One PR: the tool, the pure functions, the new prompt file, the switch, the eval additions. The
   switch is off, and production does not set it. No migration. No frontend change.
3. Code review, then the paid comparison (both arms).
4. The owner reads the comparison against question 5.
5. If adopted: a second small PR makes it the default (the new text becomes `analyst.md` version 2,
   the switch is removed) and updates the pinned declarations snapshot on purpose. Normal deploy.
6. Undoing it is reverting that PR. No data was written, so there is nothing to clean up.

## Out of scope, and how each relates

- **#268, standing preferences across conversations.** That is what the reader *says* they never
  want, stored where they can see it, and applied as exclusions in every chat. This design is what
  the reader's ratings *suggest*, recomputed each time, and never an exclusion. They meet later:
  the rated-low list is a natural thing to offer ("you have rated three love-triangle books low;
  shall I avoid them?"), and #268 decides whether to.
- **#199, audiobook and narrator taste.** The same recipe applied to narrator and recording tags:
  common among well-rated listens, and tags that go with low ratings. This design reads book tags
  only (the functions it uses are limited to them [V `style_vocab/reads.py:15-18`]). The weighting
  function is written so #199 can reuse it.
- **#257, how the Analysis page ranks "signature tropes".** The page shows raw counts; the chat
  uses lift. This design adds what #257 says lift needs, a guard against tropes with a tiny count,
  in a shared function. Switching the page to it is #257's decision, and a visible change that
  needs screenshots. Until then the page and the chat still differ on tropes, as they do today.
- **#182, conversation state (draft PR #269).** Its first slice stores what the reader asks to
  avoid in one conversation and adds its own step to capture it. It does not touch the Analyst's
  taste tool, so the two changes do not overlap [I].

## Left to the builder

- Names: the module, the tool, the switch, the output fields.
- The weights (start at 2.0, 1.5, 1.0, 0.25, 0) and the thresholds (two books for the first
  group and for "rated low"; half of tagged books; five books; fifteen books for "thin"). They are
  guesses. The unit tests pin whatever is chosen; the comparison is run once with the starting
  values, not tuned against the eval.
- Whether the counting is done in SQL or in Python over the reader's rows. Start in Python: a
  heavy reader has a few thousand trope links.
- Whether the genre loop is shared with the Analysis route now or copied until #257.
- The exact wording of Appendix B.

## Residual risks

- **Few readers rate.** For them almost nothing changes on tropes (single-book tropes move down);
  only genres and style are new. The gain may be small across the whole suite and visible only on
  the rated-low cases.
- **The profile depends on two model choices:** the Librarian calling the Analyst, and passing the
  Analyst's styles on to the search. In one baseline trace the styles were dropped. The mechanism
  counts show how often.
- **The weights are guesses**, and a rating means different things to different readers. A reader
  who uses 3 as "bad" is treated as neutral on those books.
- **Old tastes.** A reader's ratings from years ago count the same as last month's.
- **Small evidence for "rated low".** Two low-rated books and none liked is enough. Because it only
  steers targets, the cost of a wrong entry is a missed suggestion, not a hidden book.
- **The style summary can be wrong for an uneven catalog.** Only tagged books count; a reader whose
  tagged books are a small or odd part of their history gets a skewed summary.
- **Reader data in a prompt.** Trope, genre and tag names with counts go to the Analyst's model.
  No titles. This is the same kind of data the tool sends today.
- **Small case counts.** Five hold-out cases and a handful of new ones. A real but modest gain may
  not clear the noise in three repeats.

## Appendix A: the tool's output for a made-up reader

Dana, from the worked example, with 22 of her 40 books style-tagged:

```json
{
  "books_read": 40,
  "books_rated": 22,
  "basis": "ratings",
  "favourite_tropes": [
    {"trope": "Amateur Sleuth", "books": 8, "liked": 8, "rated_low": 0},
    {"trope": "Small Town Secrets", "books": 6, "liked": 5, "rated_low": 0},
    {"trope": "Cold Case", "books": 4, "liked": 3, "rated_low": 0}
  ],
  "rated_low_tropes": [
    {"trope": "Enemies to Lovers", "books": 10, "liked": 0, "rated_low": 10},
    {"trope": "Chosen One", "books": 5, "liked": 0, "rated_low": 4}
  ],
  "genres": [
    {"genre": "Fantasy", "books": 14},
    {"genre": "Mystery", "books": 13},
    {"genre": "Romance", "books": 12}
  ],
  "style": {
    "books_tagged": 22,
    "usual": {"pacing": "Measured", "humor": "Occasional Humor"},
    "common_tags": ["First-Person", "Single POV", "Dry"]
  }
}
```

Note what the genres show: "Fantasy" and "Romance" are near the top by count, because genres are
not weighted in this design. The Analyst is told to read genres as "what she reads" and the two
trope lists as "what she liked and did not". Weighting genres the same way as tropes is a small
extension if the eval shows the Analyst misreading this.

## Appendix B: `analyst_profile.md`, version 1 (proposed)

The current Analyst text [V `agents/prompt_files/analyst.md`] with its tool line replaced by:

```text
Call 'get_reader_profile' once to see this reader's taste. It is built from the books they
have read and how they rated them.
- The reader's request comes first. When they say what they want, take your targets from
  the request. Use the profile only to fill in what the request leaves open.
- When the request is open ("what next?"), build targets from favourite_tropes and the
  style section. Choose a few that belong together; do not list them all.
- rated_low_tropes are tropes on books the reader rated low. Do not choose them as
  targets. Do NOT add them to session_constraints: only things the reader says they want
  to avoid in this conversation go there.
- genres says what the reader reads most, not what they liked.
- When basis is "reads_only", the reader has rated too few books to show likes and
  dislikes: favourite_tropes then means "reads often".
- When basis is "thin", the reader has few books and the profile is weak evidence. Lean
  on the request.
```

## Appendix C: the candidate configuration

`evals/configs/reader-profile.toml`, the baseline plus one switch:

```toml
# One change from baseline.toml: the Analyst reads the rating-aware reader profile (CHAT_READER_PROFILE).
name = "reader-profile"
backend = "adk"
repeats = 3
workers = 2
max_usd = 8.0
turn_timeout_seconds = 300

[models]
librarian = "gemini-3.5-flash-lite"
analyst = "gemini-3.1-flash-lite"
critic = "gemini-3.1-flash-lite"
explorer = "gemini-3.5-flash-lite"

[settings]
ADK_MAX_LLM_CALLS = "60"
WEB_FALLBACK_MODE = "off"
# Evaluation-only switch, off in production.
CHAT_READER_PROFILE = "on"
```

The switch is read when the agents are built, like the two existing chat switches [V eval branch
`src/agentic_librarian/agents/services.py:83-89`].
