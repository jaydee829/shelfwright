# Ratings and the Analysis profile in the Librarian's picks (GH #258)

Design. Status: revised 2026-12-24 after the owner's review on PR #298, for his approval read.
Nothing is built, and nothing here changes the app. Items marked **(owner)** were decided by the
owner and are not reopened. Items marked **(call)** are the author's choices; correct any of them.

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

Six questions were put to the owner on PR #298. All six are settled. One question has come up
since and is open: whether the reader's share of a trope is still compared with the catalog. The
rest of the design is ready for the approval read.

### Settled (2026-12-24)

1. **Which rating-aware signal?** One ranked list **(owner)**. Tropes and style tags are ordered
   by the share of the reader's books that carry them, then modified by how highly those books
   were rated. There is no separate "rated low" list. See choice 1.
   - **1a. How far does a low average push a trope down?** "Push down" **(owner)**. The rating
     only reorders. A much-read, low-rated trope stays in the list, lower, with its counts.
     Nothing is cut.
   - **1b. What is "neutral"?** The reader's own average rating once they have at least five
     rated books, and 3 stars before that **(owner)**. One author's **(call)** sits on top: the
     average is never taken as higher than 4 (choice 1, the details). Say no and it is removed;
     nothing else changes.
2. **May a low rating ever hide a book?** No **(owner)**: steer, never hide. The one list does the
   steering, through its order and its counts.
3. **Should "Not for me" taps and To Read saves count as ratings?** Not in this change
   **(owner)**. Using a "Not for me" tap later needs to know why the book is not for the reader:
   the genre, or one specific thing. Asking for that is a product change of its own. To Read
   saves stay out for now, so the eval measures ratings alone.
4. **Should the chat's style profile be the same data the Analysis page shows?** The same
   per-book style tags, ranked by the same rule as the tropes and weighted by rating **(owner)**.
   The cost: the chat's summary can differ from the Analysis page. See choice 3.
5. **What result adopts it?** The pass mark is agreed as written **(owner)**. It is the result the
   eval comparison must reach before the change is switched on for readers. The list is at the
   top of "How the eval would show a gain".
6. **Must the reader see this profile before it is used?** Not for this change **(owner)**; it
   becomes a must before any later change that pushes books down or out because of ratings. Of
   the two reasons given before, one still holds (no book is hidden) and one does not (the style
   half no longer matches the Analysis page, after decision 4).

### Still open

**One question: is the reader's share compared with the catalog, or used alone?**

The owner's "proportion of books with a trope" is the reader's books with the trope, divided by
the books the reader has read. Nothing about the catalog goes into it, and the design uses that
number. The open point is the step after it. Today's chat ranking divides that share by how
common the trope is across all books [V `mcp/server.py:1625-1640`]. So it answers "which tropes
does this reader have more of than readers in general?", not "which tropes are on most of this
reader's books?". Read literally, the owner's rule drops that step. In choice 1's walk-through
it is number 2.

A made-up reader with 100 books. The catalog figures are invented; none were measured.

| Trope | On the reader's books | On all catalog books | The reader's share alone | Share against the catalog |
|---|---|---|---|---|
| Found Family | 30 of 100 | 30% | 0.30, first | 0.30 ÷ 0.30 = 1.0, second |
| Amateur Sleuth | 15 of 100 | 3% | 0.15, second | 0.15 ÷ 0.03 = 5.0, first |

The rating then modifies whichever number is chosen, in the same way.

| | Share against the catalog (today's ranking) | The reader's share alone |
|---|---|---|
| What tops the list | What sets this reader apart, which is what the Analyst searches with. | Broad tropes, for every reader. #257 describes this on the Analysis page: one large word that says little about the reader. |
| A reader who rates nothing | Keeps today's order, apart from single-book tropes moving down. | Gets a new order, like every other reader. |
| What the eval can attribute | A change in the result comes from the rating-aware profile. | Two changes are measured at once, a new ranking and the ratings. The result cannot say which one moved it. |
| Explaining it | Harder to say in one line. A rare trope on a couple of books can rank high, which is why single-book tropes are listed last. | Simple to state and to show a reader: "on 30% of your books". |

**Recommended: keep the comparison with the catalog for this change,** with the rating applied on
top as the owner described. Ranking by the reader's share alone would then be its own later
change with its own eval comparison, so each effect can be seen separately. The rest of this
document is written for the recommended variant. Choice 1 says what changes under the other.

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

1. A book the reader rated below their usual counts for less than one they did not rate.
2. A book the reader rated above their usual counts for more than one they did not rate.
3. A reader with no ratings, or with the same rating on every book, gets today's trope ranking
   with one difference: tropes on a single book come after the rest.
4. The Analyst is told the reader's main genres, and their style tags ranked by the same rule as
   their tropes. One ranking function serves both.
5. The Librarian's instruction does not grow (#259 wants it shorter).
6. The eval can switch the change on and off on the same code.

## Non-goals

- Hiding or pushing down books because of ratings (decision 2).
- "Not for me" taps and To Read saves as signals (decision 3).
- Standing preferences across conversations (#268), narrator and audiobook taste (#199), and how
  the Analysis page ranks tropes (#257). See "Out of scope".
- Changing how the search scores candidates. Ratings change what the Analyst asks for, not how the
  search ranks.
- Weighting genres by rating. Genres stay plain counts (see the note under Appendix A).
- The command-line Claude backend, which lists the Analyst's tool by name [V
  `src/agentic_librarian/agents/backends/claude.py:81`]. It keeps the old tool.

## Anti-goals (a failure even if it works)

- A reader who has rated nothing gets a trope ranking that differs from today's in any way other
  than single-book tropes moving down.
- A book is hidden or dropped because of a rating.
- A rule about ratings removes a trope or a style tag from the profile (a cut).
- One low rating sinks a trope the reader has read many times.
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

### Choice 1: one list, ordered by share and modified by rating (owner)

The owner's rule: tropes and styles are "ordered by proportion of books containing them and then
modified by the average of how highly rated books with each trope are. This essentially lets 1
list function as both lists."

**How the list is ranked.** Every trope on the reader's books gets a score from three numbers:

1. **The reader's share.** Their books with the trope, divided by their books read. This is the
   owner's own definition.
2. **How unusual that is.** The reader's share, divided by the share of all catalog books with the
   trope. 1 means the reader meets the trope as often as it turns up anyway; 5 means five times as
   often. This is today's ranking [V `mcp/server.py:1625-1640`]. Whether it is used is the open
   question.
3. **How they rated them.** The average rating of their books with the trope, divided by the
   reader's own average rating. An unrated book counts as the reader's average. Until the reader
   has five rated books, 3 stars stands in for their average.

**Score = number 2 × number 3.** Tropes on two or more of the reader's books come first, sorted by
score. Tropes on a single book come after them. Each entry shows its counts: on N books, M liked,
K rated low.

**Example: Dana, a made-up reader.** Dana has read 100 books and her average rating is 4.0. The
catalog figures are invented.

| Trope | Dana's books | 1. Her share | Catalog share | 2. How unusual | Her average on them | 3. Rating | Score | The entry shows |
|---|---|---|---|---|---|---|---|---|
| Amateur Sleuth | 15 | 0.15 | 3% | 5.0 | 4.6 | 1.15 | 5.75 | 15 books, 9 liked, 0 rated low |
| Enemies to Lovers | 20 | 0.20 | 10% | 2.0 | 2.4 | 0.60 | 1.20 | 20 books, 0 liked, 16 rated low |
| Found Family | 30 | 0.30 | 30% | 1.0 | 4.0 | 1.00 | 1.00 | 30 books, 5 liked, 5 rated low |
| Heist | 1 | 0.01 | 0.5% | 2.0 | 5.0 | 1.25 | 2.50 | 1 book, 1 liked; listed last |

What to read from it:
- "Amateur Sleuth" leads: unusual for a reader, and rated above Dana's average.
- "Enemies to Lovers" is on more of her books but rated well below her average, so its score falls
  from 2.0 to 1.2. It stays in the list, just above "Found Family". The Analyst reads its entry as
  "on 20 books, 0 liked, 16 rated low", and its instruction says not to choose such an entry as a
  target (Appendix B). Today the Analyst gets the name alone, in second place.
- "Found Family" is on the most books, but no more than on books in general, and rated at her
  average. Its score is 1.0.
- "Heist" scores 2.5 from one five-star book. It is listed after the others because one book is
  thin evidence. Today it would tie for second.
- Without number 2 (the reader's share alone) the order is "Found Family" 0.30, "Amateur Sleuth"
  0.17, "Enemies to Lovers" 0.12.

In this example the ratings move the scores a long way but not the order of the three: this is a
gentle scale. How strongly number 3 counts is a setting for the builder to tune. A steeper one
(number 3 squared, say, which makes 0.60 into 0.36) would put "Enemies to Lovers" at 0.72, below
"Found Family".

**The details behind the three numbers.**
- A book's rating is the rating on the reader's latest rated read of it. A book read twice counts
  once, as today.
- For one book, number 3 is its rating divided by the reader's average, and 1 if it is unrated.
  The rest of this document calls that the book's **rating modifier**. A trope's number 3 is the
  average modifier of its books.
- "Liked" means rated at least half a star above the reader's average. "Rated low" means at least
  half a star below. For Dana that is 5 stars, and 3 or fewer.
- **(call)** The reader's average is never taken as higher than 4. Many readers rate only the
  books they enjoyed. One who rated ten of 100 books, six 5s and four 4s, averages 4.6; without
  the limit their 4-star books would count for less than books they never rated, and a reader
  whose only ratings are 5s would get nothing from rating.
- Nothing is cut (decision 1a). The list holds up to 15 entries, so a trope pushed below fifteenth
  place is not shown: a size limit, not a rule about ratings.
- The code adds 1 to each catalog count so that a trope the catalog barely has cannot divide by
  almost nothing [V `mcp/server.py:1636`]. The example leaves that out.

**Why this is the earlier draft's option A without its second list.** Option A let each book vote
for its tropes with a weight set by its rating, and divided a trope's votes by all the votes the
reader's books cast. Measured against the reader's own average, an average book casts one vote,
so the votes cast come to the number of books, N. For a trope on n of those books,

    votes ÷ N  =  (n ÷ N) × (votes ÷ n)  =  share × average modifier  =  number 1 × number 3

For Dana's "Enemies to Lovers": sixteen 2-star books vote 0.5 each and four unrated books vote 1,
which is 12 votes; 12 ÷ 100 = 0.12, and 0.20 × 0.60 is also 0.12. Dividing by the catalog share
gives the score above. (Where 3 stars or the limit of 4 stands in for the reader's average, the
votes cast differ from N by one factor that is the same for every trope, so the order is the
same.) Only the separate "rated low" list is dropped.

**Why unrated books count as the reader's average.** Most books are unrated. If number 3 were
taken over rated books only, a trope on 30 books with one 1-star rating would lose two thirds of
its score or more on a single rating. With the 29 unrated books counted in, its number 3 is about
0.98. It also means a reader who rates nothing gets today's order.

**Why the reader's own average: Sam, who only uses 3 to 5.** Sam has rated 20 books: six 3s,
eight 4s and six 5s. Sam's average is 4.0. For Sam a 3 is a disappointment.

| Sam's rating | Modifier if every reader's average were taken as 3 | Modifier with Sam's own average |
|---|---|---|
| 3 | 1.00 | 0.75 |
| 4 | 1.33 | 1.00 |
| 5 | 1.67 | 1.25 |

With 3 for everyone, nothing Sam rates could ever push a trope down: a 3-star book would count
the same as an unrated one. With Sam's own average, a trope on five of Sam's 3-star books loses a
quarter of its score and shows "on 5 books, 0 liked, 5 rated low". A reader who rates every book
the same gets the same modifier on every book, so they get today's order, whether the ratings
are all 5s or all 2s.

**What the rule does for each kind of reader:**

| Reader | Trope list | Style |
|---|---|---|
| Rates nothing, or rates every book the same | Every book gets the same modifier: today's ranking, with single-book tropes moved below the rest. | Ranked by share alone. |
| Has ten books | Mostly single-book tropes, each showing a count of 1, marked as a thin history; genres carry more of the picture. | Usually empty: a style tag needs five books. |
| Rated a much-read kind low (Dana) | That kind's tropes score lower and show their counts. | The same for its style tags. |
| Rates only books they liked | Their average is taken as 4 at most (call): their 5s count for more than unrated books, their 4s the same. | The same. |

**If the owner chooses the reader's share alone,** this changes. The score becomes number 1 ×
number 3, and the tool no longer counts tropes across the catalog. Goal 3 and the first anti-goal
go: a reader who rates nothing no longer gets today's order, because every reader's order
changes. The tests that pin today's order (`_lift_ranked`'s order for unrated and equally rated
histories) are replaced by tests that pin the plain-share order. And the eval baseline no longer
isolates the ratings: the comparison would need a third arm (the plain share with ratings
ignored) to tell the two effects apart [I]. The builder's question about a catalog comparison
for style tags also goes away.

**Considered and not chosen.**
- *A separate "rated low" list* (the earlier draft). The owner's one list does both jobs.
- *A cut:* leaving out a trope whose rated books average below the reader's average on two or
  more ratings. Not chosen (decision 1a): it would hide part of the reader's history from the
  Analyst on as few as two ratings, and "steer, never hide" applies to the profile too.
- *Liked against disliked, rated books only.* Nothing to say for a reader who rates nothing, and
  it throws away unrated books, usually the majority.
- *A taste vector* (averaged embeddings of the tropes on liked books). Nobody can check it by
  hand; a reader who loves cozy mysteries and grimdark fantasy gets a point close to neither
  (#70's lesson); and it would change how the search ranks, a second change in one measurement.

The one list cannot find a dislike from one bad book, and it says nothing new about a reader who
rates nothing. Both are intended.

### Choice 2: how low ratings are used

**Steer only (owner, decision 2).** With one list, the steering is the order plus the counts:
low-rated tropes sit lower, and the Analyst is told not to choose an entry with more low ratings
than liked ones as a target. It never puts such a trope into `session_constraints`, which the
search treats as exclusions. A book carrying the trope can still be found and picked if it
matches the request.

Not in this change: ranking books with a low-rated trope lower in the search (it needs a new
input to the search and changes ranking for reasons the reader cannot see), and treating
low-rated tropes as exclusions (that is #268, with a list the reader can edit). If the eval shows
low-rated kinds still being picked, the first lever is a steeper scale for number 3.

### Choice 3: the style profile, and how it is passed

**Which agent reads it: the Analyst.** It already owns "the reader's taste", already calls one
taste tool, and already writes the `styles` targets as exact approved tags. The Librarian's
instruction and tools do not change. The Critic is not given the profile in this change.

**One tool, not two (call).** With the switch on, the Analyst gets a new tool,
`get_reader_profile`, in place of `get_user_trope_preferences`. One tool means one call and one
extra model round trip, as today. A second tool beside the old one would cost a round trip on
some turns and be skipped on others.

**Style is ranked by the same rule as tropes (owner, decision 4).** One function takes "which of
the reader's books carry this item, and how each was rated" and returns the share, the average
modifier and the counts. Tropes and style tags both go through it. For style, "the reader's
books" means their style-tagged books, because an untagged book has no style [V
`style_vocab/reads.py:3-9`].
- **The style scales.** There are eight (pacing, prose density, depth, humor and so on), and a
  book has at most one tag on each [V `style_vocab/vocabulary.py:204-301`, `db/models.py:745`].
  For each scale the tool names the tag with the highest weighted share: each book with a tag on
  that scale counts with its rating modifier. (The earlier draft said "most common tag".) The
  minimums stay: the tag is named only when it holds at least half of that scale's weight and at
  least five of the reader's books carry it. A named tag, unlike the radar's mean, cannot turn
  "half slow, half fast" into "medium".
- **The other style tags** come from the pick-several fields the style cloud counts: perspective,
  structure, tone, prose style and dialogue [V `style_vocab/vocabulary.py:319-431`,
  `style_vocab/reads.py:187-194`]. Up to 8 are listed, in the ranking's order, each with the
  same three counts as a trope. A tag needs at least five of the reader's books.

Every name is an approved tag spelled exactly, so the Analyst can pass it straight to the search.

**What weighting style costs.** The chat's style summary can now differ from the Analysis page.
The page counts every tagged book the reader read and does not read the rating [V
`api/analysis.py:98-117`]. The chat will say what they liked. Dana shows the gap. Of her 34
tagged books, 16 are "Fast-Paced" (fourteen rated 2, two unrated), 14 are "Measured" (ten rated
5, four unrated) and 4 are "Brisk" (unrated). By plain count the most common pacing is the one
she rated low, and none reaches half: the earlier draft would have named none, and the page's
radar shows an average of the three. Weighted by rating, "Measured" holds 56% (16.5 of 29.5) and
is named. This is the same split tropes already have between the page and the chat (#257). Both
read the same per-book tags [V `style_vocab/reads.py:138`], so they cannot disagree about the
data, only about what is summed up: what was read, or what was liked.

**Is there a catalog comparison for style tags? Checked in the code.**
- Nothing computes one today. The only per-tag count in the style code counts links across
  books, authors, narrators and editions together [V `style_vocab/service.py:1400-1405`,
  `service.py:1568-1580`], and the page's style cloud is a plain count over the reader's own
  books [V `api/analysis_style.py:120-127`].
- The data for one exists: every tagged book's approved tags can be read in one statement [V
  `style_vocab/reads.py:366-377`], tagged books are identified by one rule [V
  `style_vocab/reads.py:110-116`], and the link table is indexed by tag [V `db/models.py:744`].
  It would be one new grouped query, over tagged books only.
- Whether it is sensible could not be settled: that needs a count of tags across the catalog,
  and no query was run for this document. For the pick-several tags the trope argument should
  carry over: a tag most books carry would otherwise sit near the top for every reader [I].
  Against that, #257 notes the style cloud "has not shown the same skew" as tropes. For the
  scales it is less clear still: the "at least half" rule already picks inside one reader's
  books [I]. It is listed under "Left to the builder".

**The tool's output.** Names and counts only. No titles, no authors, no dates. A made-up example
is in Appendix A. In outline:
- `books_read`, `books_rated`, and `basis`: `"thin"` when the reader has fewer than fifteen books;
  otherwise `"ratings"` when at least five books are rated, and `"reads_only"` when fewer are.
- `tropes`: up to 15, ordered as in choice 1, each with its three counts.
- `genres`: up to 6, with book counts. This still says something for a reader with ten books.
- `style`: the named tag for each scale that passes the minimums, then the other tags.

**Size.** At most about 2,400 characters, enforced in code. That is roughly 600 tokens, against
roughly 130 for today's 20 names [I, at four characters a token]. It is read once per Analyst run,
by the Analyst's model, at $0.25 per million input tokens: about $0.00015 a run, about 1% of the
$0.0165 a message step costs today [I, from `evals/prices.toml` on the eval branch and #193's
figures]. The Librarian never receives it.

### Choice 4: which rule lives where

| Rule | Where | Why there |
|---|---|---|
| The three numbers; the reader's average; latest rating wins; a book counts once | Tool (code) | Arithmetic. Testable; must be the same for every provider. |
| One ranking function for tropes and style tags; multi-book tropes first; the style minimums | Tool | A model would apply it differently each time. |
| Only approved tropes, only justified links | Tool | As today. |
| No titles in the output; the size cap; the caps on each list | Tool | Privacy and cost must not depend on wording. |
| `basis` (ratings, reads only, thin) | Tool | A fact about the data. |
| What each field and count means | Tool description | The model reads it with the tool, and it travels with the tool to any backend. |
| The reader's request beats the profile | Analyst instruction | Judgement: how much of the profile fits this request. |
| Use the profile to fill what the request leaves open | Analyst instruction | Judgement. |
| An entry with more low ratings than liked ones is not a target, and never a constraint | Analyst instruction, and counted by the eval | The instruction asks, and no code turns the list into exclusions. The eval counts exclusions sent on cases where the reader stated none. |
| Anything about ratings or profiles | **Not** the Librarian's instruction | #259. |

## Prompt changes

With the switch off, no prompt text changes and the agents are built exactly as today.

With it on:
1. **A new prompt file, `agents/prompt_files/analyst_profile.md`, version 1**, pinned in
   `manifest.json` and added to `chat_prompt_versions()` so eval runs record it. It is the current
   Analyst text with the line about the tool replaced by about 1,400 characters. Proposed text in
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
| Reader has history but no ratings | Today's ranking with single-book tropes last; every "liked" and "rated low" count is 0; `basis` "reads_only". |
| Fewer than five rated books | 3 stars stands in for the reader's average. The ratings still modify the order; `basis` "reads_only". |
| Every book rated the same | Every book gets the same modifier: today's order with single-book tropes last. |
| Every book rated 1 or 2, not all the same | The ratings are read against the reader's own average, so the 2s count as their better books. The profile cannot say "this reader liked nothing" (see "Residual risks"). No division by zero: the reader's average is at least 1, and so is the number of books. |
| No book is style-tagged, or no tag is on five books | `style` is empty. |
| A rating outside 1 to 5 in an old row | Treated as unrated. (The importer already stores Goodreads' 0 as empty [V `src/agentic_librarian/imports/parsing.py:230-235`].) |
| The query fails | The tool returns a short error result, as other tools do; the Analyst answers from the request. Logged without reader text. |
| The Librarian does not call the Analyst | Nothing reaches the turn, as today. Counted in the eval. |
| The Analyst does not call the tool | As today (about 5 of 123 runs [M]). |

## Testing

TDD, unit tests first. The realistic ways this goes wrong, and the test for each:

**The ranking, as a pure function (no database), run for tropes and for style tags:**
- *A default modifier shifts every reader.* For generated histories with no ratings, the new order
  is `_lift_ranked`'s order with single-book tropes moved after the others and nothing else
  changed. Parametrised over several histories, not one.
- *Equal ratings are not neutral.* The same history with every book rated 5, then 3, then 2, gives
  the same order as with no ratings.
- *The wrong average.* Four rated books: 3 stars is used. Five: the reader's own average. Sam's
  ratings give the modifiers in the table above, and a trope on five of Sam's 3-star books counts
  as rated low. An average of 4.6 is taken as 4.
- *Division by zero.* A reader with two books; a reader with none; a trope the catalog lacks.
- *One bad book sinks a trope.* A trope on 30 books with one 1-star rating keeps at least 95% of
  its unrated score.
- *A low-rated trope keeps its score, or disappears.* Dana's example gives the four scores in the
  table: "Enemies to Lovers" is second, still in the list, with counts 20, 0 and 16; "Heist" is
  last.
- *A rare one-off outranks real favourites.* A trope on one five-star book that is rare in the
  catalog ranks below every trope on two or more books. With ten books the result is `basis`
  "thin", single-book tropes show a count of 1, and genres are filled.
- *A re-read counts twice, or an old rating wins.* A book read twice with ratings 2 then 5 counts
  once, with the 5.
- *Bad ratings, unstable order.* 0, 6 and empty are unrated. Ties break by count, then name.

**The style part:**
- An untagged book adds nothing. A scale is named only at half the weight or more and five books
  or more. Dana's pacing is "Measured" although "Fast-Paced" is on more of her books; with her
  ratings removed she gets no pacing entry.
- Another style tag needs five books, and carries the same counts as a trope.
- Every style name returned is an approved tag spelled as the vocabulary spells it.

**The tool:**
- The output has one trope list and no other. It never contains a title or an author name, and
  stays under the size cap for a reader with 1,000 books.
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

**The pass mark (owner, agreed 2026-12-24).** This is the result the eval comparison must reach
before the change is switched on for readers. The eval is run twice on the same cases: once as
the Librarian is today, and once with the new profile. The change is adopted only if all of these
hold:

1. **It fixes the fault.** New made-up readers have rated their most-read kind of book low. Today
   they are still offered that kind. With the change they are offered it clearly less often, by
   more than run-to-run noise (the intervals the comparison reports over 3 repeats).
2. **Nothing else measured gets worse:**
   - picks are still close to the favourites we hide from a reader's history as a test;
   - the automatic checks hold (the right tools called, stated limits respected);
   - two different readers still get different books for the same request;
   - cost and speed stay the same.
3. **The AI judge's "customized" score is a hint only**, until the owner's labels show the judge
   agrees with him 80% of the time.

The rest of this section is the detail for the builder. Each part of the eval, and what it can
show:

- **New "rated low" cases (code-checked, the main evidence; pass mark 1).** A new persona whose
  most-read kind is rated low and a smaller kind rated high. Cases ask an open question ("what
  should I read next?", "three for the weekend") and require that no pick carries the low-rated
  kind, using the case format's existing `must_not_have_genres` and `must_not_have_tropes`. They
  check the picks, not the profile, so they need no "rated low" list. Today's Analyst is told this
  reader prefers the kind she rated low, so the baseline should fail these often.
- **"No harm" personas.** One who rates nothing, one who rates everything 5, one with ten books,
  and one who uses only 3 to 5 like Sam. Their cases must not get worse. Their tool output is
  also checked in unit tests against today's ranking, which is the stronger guarantee.
- **The hold-out grader (code-checked; "close to hidden favourites").** It hides a reader's ten
  most recent well-rated books and asks whether they, or books sharing their tropes, come back.
  Counting liked books for more should raise "closeness". There are five hold-out cases, so only a
  large change will show; the new persona gets a hold-out case too.
- **Persona sensitivity ("different readers, different books").** Measured as overlap: how many
  books two different personas get for the same request. The first baseline measured 0.005 over 84
  pairs (#193), which is almost none. It cannot improve. It is a guard: it must not rise.
- **The `customized` judge (pass mark 3).** It asks whether the picks fit this reader's profile,
  and its rubric already counts picks that "resemble the kind of book the reader rated low"
  against a yes [V eval branch `evals/rubrics/customized.v1.toml`]. It should rise.
- **No code scorer worse ("the automatic checks hold").** All existing scorers, read with the
  comparison's intervals. The ones most at risk: `tools_expected` (a renamed tool), `why_grounded`
  (reasons citing tropes), and `constraints_to_search` (a low-rated trope wrongly sent as an
  exclusion would show up here and in a new count of exclusions on cases where the reader stated
  none).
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

1. The owner approves this design, with his answer to the open question.
2. PR #290 (eval part 2) merges first; this work builds on its switches and comparison.
3. One PR: the tool, the pure functions, the new prompt file, the switch, the eval additions. The
   switch is off, and production does not set it. No migration. No frontend change.
4. Code review, then the paid comparison (both arms).
5. The owner reads the comparison against the pass mark.
6. If adopted: a second small PR makes it the default (the new text becomes `analyst.md` version 2,
   the switch is removed) and updates the pinned declarations snapshot on purpose. Normal deploy.
7. Undoing it is reverting that PR. No data was written, so there is nothing to clean up.

## Out of scope, and how each relates

- **#268, standing preferences across conversations.** That is what the reader *says* they never
  want, stored where they can see it, and applied as exclusions in every chat. This design is what
  the reader's ratings *suggest*, recomputed each time, and never an exclusion. They meet later:
  an entry with many low ratings is a natural thing to offer ("you have rated three love-triangle
  books low; shall I avoid them?"), and #268 decides whether to.
- **#199, audiobook and narrator taste.** The same recipe applied to narrator and recording tags.
  This design reads book tags only (the functions it uses are limited to them [V
  `style_vocab/reads.py:15-18`]). The ranking function is written so #199 can reuse it.
- **#257, how the Analysis page ranks "signature tropes".** The page shows raw counts; the chat
  uses the comparison with the catalog. This design adds what #257 says that ranking needs, a
  guard against tropes with a tiny count, in a shared function. Switching the page to it is
  #257's decision, and a visible change that needs screenshots. Until then the page and the chat
  differ on tropes, as they do today, and after this change on style too.
- **#182, conversation state (draft PR #269).** Its first slice stores what the reader asks to
  avoid in one conversation and adds its own step to capture it. It does not touch the Analyst's
  taste tool, so the two changes do not overlap [I].

## Left to the builder

- Names: the module, the tool, the switch, the output fields.
- How strongly number 3 counts (start with the plain ratio in choice 1), and whether it needs a
  ceiling for a reader with a very low average (a 5 from a reader who averages 2 counts ×2.5).
  The thresholds: two books for the first group; five rated books before the reader's own average
  is used, and its limit of 4; half a star for "liked" and "rated low"; half the weight and five
  books for style; fifteen books for "thin". They are guesses. The unit tests pin whatever is
  chosen; the comparison is run once with the starting values, not tuned against the eval.
- **Whether style tags are compared with the catalog.** Count how the tags are spread over the
  tagged catalog books first (one read-only query). Suggested start: no comparison, because #257
  reports that the style cloud has not shown the skew tropes show; add it for the pick-several
  tags if the count shows a few tags on most books [I]. See choice 3 for what the code has.
- Whether the "other style tags" include the kind-of-humor field, which the style cloud leaves
  out [V `style_vocab/vocabulary.py:303-318`].
- Whether the counting is done in SQL or in Python over the reader's rows. Start in Python: a
  heavy reader has a few thousand trope links.
- Whether the genre loop is shared with the Analysis route now or copied until #257.
- The exact wording of Appendix B.

## Residual risks

- **One list has no named "rated low" list.** The Analyst cannot quote one; it has to read the
  counts on each entry. Nothing in the design depends on a named list, and the eval's new cases
  check the picks. But a model can skim past a count more easily than past a heading.
- **The starting scale is gentle, and a guess.** In Dana's example the low-rated trope loses 40%
  of its score but keeps its place above "Found Family". The order alone does not say "avoid";
  the counts and the Analyst's instruction do the rest. If the eval shows such tropes still
  chosen, make number 3 count for more.
- **Few readers rate.** For them almost nothing changes on tropes (single-book tropes move down);
  only genres and style are new. The gain may be small across the whole suite and visible only on
  the rated-low cases.
- **A reader's own average hides the level.** A reader who dislikes everything they read looks
  the same as one who likes everything: ratings are read against each other. The limit of 4
  covers only the reader who rates nothing but favourites.
- **The chat's style summary can differ from the Analysis page**, which shows what was read. A
  reader comparing the two may be puzzled. Tropes already differ the same way (#257).
- **Weighted style rests on few books.** Only tagged books count, and a book must also be rated
  to move the style order. For many readers that is a handful, so style will mostly follow what
  they read, and an odd set of tagged books gives a skewed summary.
- **The profile depends on two model choices:** the Librarian calling the Analyst, and passing the
  Analyst's styles on to the search. In one baseline trace the styles were dropped. The mechanism
  counts show how often.
- **Old tastes.** A reader's ratings from years ago count the same as last month's.
- **Reader data in a prompt.** Trope, genre and tag names with counts go to the Analyst's model.
  No titles. This is the same kind of data the tool sends today.
- **Small case counts.** Five hold-out cases and a handful of new ones. A real but modest gain may
  not clear the noise in three repeats.

## Appendix A: the tool's output for a made-up reader

Dana, from choice 1, with 60 of her 100 books rated and 34 style-tagged:

```json
{
  "books_read": 100,
  "books_rated": 60,
  "basis": "ratings",
  "tropes": [
    {"trope": "Amateur Sleuth", "books": 15, "liked": 9, "rated_low": 0},
    {"trope": "Enemies to Lovers", "books": 20, "liked": 0, "rated_low": 16},
    {"trope": "Found Family", "books": 30, "liked": 5, "rated_low": 5},
    {"trope": "Heist", "books": 1, "liked": 1, "rated_low": 0}
  ],
  "genres": [
    {"genre": "Mystery", "books": 38},
    {"genre": "Fantasy", "books": 31},
    {"genre": "Romance", "books": 22}
  ],
  "style": {
    "books_tagged": 34,
    "usual": {"pacing": "Measured", "humor": "Occasional Humor"},
    "tags": [
      {"tag": "Single POV", "books": 12, "liked": 9, "rated_low": 0},
      {"tag": "Atmospheric", "books": 11, "liked": 8, "rated_low": 1},
      {"tag": "First-Person", "books": 18, "liked": 6, "rated_low": 8},
      {"tag": "Dual POV", "books": 14, "liked": 0, "rated_low": 13}
    ]
  }
}
```

"Enemies to Lovers" is second: still in the list, with counts that say she rated sixteen of its
twenty books low and liked none. "Dual POV" is the same case among the style tags, whose order
here is for illustration only.

Genres are plain counts in this design. The Analyst is told to read genres as "what she reads"
and the trope list as "what she liked". Weighting genres like tropes is a small extension if the
eval shows the Analyst misreading this.

## Appendix B: `analyst_profile.md`, version 1 (proposed)

The current Analyst text [V `agents/prompt_files/analyst.md`] with its tool line replaced by:

```text
Call 'get_reader_profile' once to see this reader's taste. It is built from the books they
have read and how they rated them.
- The reader's request comes first. When they say what they want, take your targets from
  the request. Use the profile only to fill in what the request leaves open.
- tropes is one list, strongest evidence of liking first. Each entry gives three counts:
  books (how many of the reader's books carry it), liked (how many of those they rated
  above their usual) and rated_low (how many they rated below it). The tags in the style
  section are ordered and counted the same way.
- When the request is open ("what next?"), build targets from entries near the top with
  more liked than rated_low, and from the style section. Choose a few that belong
  together; do not list them all.
- An entry with more rated_low than liked is something the reader has read but did not
  enjoy. Do not choose it as a target. Do NOT add it to session_constraints: only things
  the reader says they want to avoid in this conversation go there.
- An entry with books = 1 rests on a single book: weak evidence.
- genres says what the reader reads most, not what they liked.
- When basis is "reads_only", the reader has rated too few books to show likes and
  dislikes: the order then means "reads often".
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
