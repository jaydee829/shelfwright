# Storing a book's series and its position (GH #300)

Design. Status: draft for owner approval (2026-12-23), revised 2026-12-24 after the owner's
review on PR #302. Nothing is built, and nothing here changes the app or its data. Items marked
**(owner)** were said by the owner on issue #300, issue #285 or PR #302 and are not reopened.
Items marked **(call)** are the author's choices; correct any of them.

> **As built: the owner's rulings and the series merge (2026-12-25, ADR-110).** Where this
> design and the code differ, the code and ADR-110 hold. In short:
> - The operator's file is the links backfill's corrections file; its rulings are `link`
>   (gives the links and creates the row when none exists), `name`, `merge`, `not_a_series`
>   and `restore`, through the same report and SHA-256-pinned apply. "Take Hardcover's" and
>   "take the label's" were not built: a `link` line gives the links themselves.
> - The series merge ("What merging two series costs") is a ruling, not a class of its own.
>   Differences from the text: the merged row's Hardcover id goes to `alias_hardcover_ids`
>   (a new column) when the survivor has one; a merge of two rows that both carry Hardcover
>   ids is allowed when the owner names it, EXCEPT when they share a work (an umbrella and
>   its arc), which is never merged; order decisions are not carried (nothing writes them).
> - New, not in this design: "not a series" (a row kept, marked, with its links removed;
>   every writer holds back links to it by its Hardcover ids, or, for a row with none, by its
>   exact name unless the book's author has a live row of that name), and migration
>   `f2a3b4c5d6e7` with four columns on `series` (merged Hardcover ids and row ids, the
>   owner's name mark, the dismissal mark). Goal 3 ("no existing table
>   gains a column") still holds for every table but the new `series`.
> - R3 is unchanged (no key is recomputed). The owner approved one narrow use of trailing
>   kind words: a book's own label and Hardcover's series for that book agree when they differ
>   only by a trailing Duet, Duology, Trilogy, Quartet, Saga or Series at an equal position
>   (`compare.find_disputes`). It renames and joins nothing.
> - The dry run lists `merge_candidates` and `dismissal_candidates`, each entry with the line
>   that would rule it.

> **As built: the reader's place and the refusal of later volumes (2026-12-28, ADR-118).** From "Slice (b)",
> only the function and part 4, the presenting tool, behind `CHAT_SERIES_ORDER`. Parts 1 to 3 (the agents'
> new tool, the fields and the swap in the candidate search, the Critic) are replaced by
> `2026-12-28-agent-jobs-design.md`. Two differences: when several series refuse a book, the message names
> the smallest whose next volume may itself be offered, not simply the smallest; and a book the reader has
> finished is never refused, also when the copy they read has no link to the series.

> **As built: the series line (2026-12-28, ADR-125).** From "Slice (c)", what the reader sees; bare stored titles are
> not part of it. Differences, all from the owner's approval of a mock-up on 2026-12-28:
> - The line is short and under the author: "City Watch #1 · Discworld #8", "The Kingkiller Chronicle #2.5", "The Camel
>   Club #1-3", the bare name when there is no number. Not "Book 1 of ...", and not under the title.
> - At most two series are shown, the smallest and the largest. "Keep them all" holds for what is stored.
> - Also on "Rate past books", which did not exist when this was written.
> - The screens leave a title's label out where the links bear it out, without a change to the stored title. So what a
>   reader sees no longer waits for the retitle.
> - Of the three readers of the label under "Titles", the library search is moved: it also matches the name and number
>   of any series the book is in. The "because" line needs nothing until titles change: it is matched by the lookup's
>   title rule since #285. The `reader_asked` check, bare titles for new works and the retitle are still to do.

> **As built: bare stored titles (2026-12-29, ADR-129).** The rest of "Titles" and of "Slice (c)". Differences:
> - The retitle is a tool of its own (`scripts/retitle_works.py`), not a `--retitle` of the links backfill. It also
>   removes loose spaces and sets a title by hand, and it can be undone from its report.
> - The label goes by the screen's rule (ADR-125): every part understood, every series linked, at that number.
> - Two more readers of the label were found than the three under "Titles": the links backfill itself, which lost the
>   label's vote, and the style scout, which kept the series' name out of a tag by the title alone.
> - The lookup asks the links when the label asked for names another volume than the bare work is.

Evidence markers:
- **[V `path:line`]** read in the code at that place on `origin/main` (e9af14b), or on a named
  branch: `fix/285-catalog-match` (1ee07b9, PR #295; merged into `main` on 2026-12-23, after
  these lines were read) or `feat/193-eval-part2` (8f41b7d, draft PR #290).
- **[D]** read in Hardcover's API documentation, through Context7 (library
  `/hardcoverapp/hardcover-docs`), on 2026-12-23, or on 2026-12-24 where that date is given.
- **[L]** checked with a live request on 2026-12-24, by the session that answered the review,
  and posted on PR #302: Hardcover's GraphQL API with a working key, and Open Library without
  a key.
- **[F `file`]** read in a recorded API response kept in this repo.
- **[R]** read in a posted result or note (an issue comment, an ADR, the bug log), named there.
- **[A]** assumed or remembered, not checked. **[I]** the author's inference.

What was run: nothing for the first draft. For the revision, read-only requests about five
books (the [L] items). Still not run: any test, any model call, any database query, any MLflow
query, any request to Google Books (its unauthenticated quota was used up on the day).

Words used here:
- A **work** is one book as the catalog knows it. An **edition** is one format of it (ebook,
  audiobook, paperback, hardcover).
- A **scout** asks one outside source about a book. The fast scouts are Hardcover, then Google
  Books, then Open Library. The **record guard** decides whether a source's record is the book
  that was asked for.
- A **series label** is the text a Goodreads export puts after a title: "Fourth Wing (The
  Empyrean, #1)". The **position** is the number in it.
- A **main volume** is a book at a whole-number position of 1 or more. A novella at 0.5 or 1.5
  and a prequel at 0 are not main volumes.
- A **universe list** is a large series that gathers several smaller ones: Discworld holds the
  City Watch books, the Death books and others. The smaller ones carry the plot lines.
- The **Librarian** is the chat agent the reader talks to. The **Analyst** turns the reader's
  request into search targets for it. The **Critic** ranks candidates for it. The **Explorer**
  searches the web for books the catalog does not hold.
- **Folding** a name means reducing it to what identifies it: lower case, no accents, no
  punctuation.
- The **works-merge tool** joins two works that are the same book into one. **Plan, report,
  apply** is this repo's way of changing prod data: a dry run writes a report listing every
  row it would touch, the owner reads it, and the apply does exactly that list or refuses.
- The **eval suite** runs scripted conversations with made-up readers (**personas**) and scores
  them (#193). A **code scorer** is a check done by code on what happened in a run.

## Questions for the owner

**Nothing is open.** The owner answered all ten questions on PR #302 in two comments on
2026-12-24, and the author's reading of the code and of the live facts raised no new one. The
design is ready for his approval read. What still needs a check before code depends on it
(Google Books; one Hardcover request) is a build step, not a question for him; see "First
build step".

The numbers are the ones used in the first draft and on PR #302.

### Settled (2026-12-24)

1. **Which shape?** A `series` table and a `work_series` link table that holds the position.
   Owner: "Agreed."
2. **Is Hardcover's own series id the identity, with the name only for display?** Owner: "Yes".
3. **When Hardcover and the title label disagree.** Owner: "A disagreement should probably
   trigger looking for other sources." So Open Library is asked, and Google Books too if the
   first build step finds it usable. What two of the three agree on is stored. If no two agree,
   nothing is stored for that book and it is listed for the owner. Owner, on that rule: "Ok, I
   like that." See "When Hardcover and the label disagree".
4. **A book in several series.** The owner named Discworld, where the sub-series "are really
   the series because they have the continuous plot lines". The live data shows Hardcover's
   "featured" mark cannot choose between them, so that recommendation is withdrawn. Every
   series a book is in is stored with its position, and "which volume next" is checked in each
   of them, not in one chosen series. On screen the smallest series comes first and the larger
   after it: "Book 1 of City Watch · Discworld #8". Owner: "Agreed, smallest first, keep them
   all."
5. **May "same author, same series, same position" ever join two works without a person
   looking?** No for works already in the catalog: they are listed, and the owner promotes the
   pairs that are right. For a new lookup, only when two facts agree. Owner: the case "seems
   very unlikely", and this handling "will work".
6. **How strict is "no later volume first"?** Owner: "So strict then? I agree with that. Books
   farther on can be mentioned as part of a justification, but shouldn't be offered as a
   recommendation." The rule, exactly: in a series whose order matters, the reader's next
   unread main volume may be offered. Any main volume further on is refused as a pick, unless
   the reader wrote that book's title in the conversation. The rule is on picks only. It never
   reads the text of a reason or of a reply, so a later book may be mentioned there.
7. **Series where order does not matter.** A flag on the series row. Owner: "Yes." Three
   points followed, all settled:
   - *A book in several series.* A pick is held back if it is out of order in **any** of its
     series whose order matters. Owner: "So it's an OR as opposed to an AND, that makes sense.
     I agree with that setup to make sure we don't offer out of order."
   - *Who decides whether order matters.* A rule from the data, then a one-time question to a
     scout, then the owner's override. The scout's question is in from the start. Owner: "a
     scout is the proper agent to use for series order determination. Your mulit-pronged
     approach is good."
   - *When the data rule and the scout disagree, or the scout is unsure.* The series is listed
     for the owner's ruling, and "order matters" is in force until he rules. No second model
     (a discriminator) judges these for now. Owner: "It might be easiest to start with me and
     see how many we get before we add another discriminator and the effort that goes into
     it." The first order report shows how many there are.
8. **Do stored titles become bare ("Fourth Wing")?** Yes, as the last step. Owner: "Agreed".
9. **The backfill's dry run.** Approved once the tool has been reviewed; the apply is a
   separate approval after the report has been read. Owner: "Agreed". The request count has
   grown a little since he agreed; see "The backfill".
10. **Hardcover's own id for each book.** Recorded in the report, with works that share one
    listed as duplicate candidates; storing it is a follow-up. Owner: "Agreed, let's see if it
    gets us anything first."

### Still open

None.

## Intent and why

Three things go wrong today because the catalog does not know which series a book is in.

- **The same book is stored twice.** A Goodreads import stores "Fourth Wing (The Empyrean,
  #1)"; a chat lookup stores "Fourth Wing". Prod holds 22 such pairs [R #285, 2026-12-23].
  The reader's "already read" and "not for me" marks are kept per work, so they do not apply
  to the twin.
- **The Librarian has to remember series order.** Its instruction says to offer the first book
  of a series or the reader's next unread one. No tool tells it which book that is.
- **A book published under two titles cannot be recognised.** "Rivers of London" and "Midnight
  Riot" are one book. **(owner)** Two works by one author at the same position of the same
  series are the same book whatever their titles. **(owner)** This complements a match on the
  source's alternative titles; it does not replace it.

The owner moved #300 into the current milestone because series data should improve what the
Librarian recommends, "such as in the evals when the wrong book in a series is offered".
**(owner)**

## Today, traced through the code

### Where series text enters

1. **The import.** The parser copies the title cell as written [V
   `src/agentic_librarian/imports/parsing.py:251`]. The worker passes it on unchanged [V
   `imports/worker.py:79`, `:98`]. The fast pass puts the title asked for into the row it
   persists [V `enrichment/two_phase.py:85`], and a new work takes that title [V
   `etl/persist.py:368-369`]. So an imported work's title carries the label.
2. **Chat.** `enrich_and_persist_work` takes the title the Librarian typed, usually bare, and
   goes down the same path [V `mcp/server.py:1749-1784`].
3. **Hardcover.** The scout searches by title, and each search result carries `series_names`
   and `featured_series_position` [V `scouts/metadata_scout.py:431-433`, `:499-500`]. The
   second request, which fetches the book, does not ask for series at all [V
   `metadata_scout.py:539-568`].
4. **Google Books and Open Library** supply no series: the Google scout's result has no such
   key [V `metadata_scout.py:347-362`], and the Open Library scout asks only for `key`,
   `title`, `subtitle`, `author_name` and `first_publish_year` [V
   `scouts/open_library.py:90`].
5. **The style scout** (the model call that researches how a book is written) is asked to
   state the book's series and position as a check that it found the right book [V
   `style_vocab/prompt_files/research_work.md:10`, `:29-30`]. The answer stays inside the
   stored research note [V `db/models.py:870`]. In production the scout is never told a
   series [V `style_vocab/pipeline.py:232`].

### Where it is used, and where it is dropped

- The record guard uses Hardcover's series names and position for two decisions: a title
  such as "Dungeon Crawler Carl Book 4" is accepted for the book at position 4 of that series
  [V `scouts/record_guard.py:272-287`], and a later volume is refused when the title asked for
  is the series name [V `record_guard.py:352-371`].
- Then the data is dropped. The merge of the scouts' records copies page count, description,
  rating, cover and length [V `metadata_scout.py:973-981`] and never reads the series keys.
  `Work` has no series column [V `db/models.py:95-129`]. Hardcover's book id and its
  alternative titles are dropped the same way.
- The existing-work lookup compares titles after lower-casing and trimming spaces only [V
  `two_phase.py:141-149`], so "Fourth Wing" does not find "Fourth Wing (The Empyrean, #1)".
  PR #295 (merged 2026-12-23) fixes the lookup by ignoring a trailing label
  (`without_series_label`) [V branch `fix/285-catalog-match`,
  `pitches/title_match.py:118-151`]. It does not store the series.

### Every place that treats a series label in a title specially

| Where | What it does |
|---|---|
| `scouts/record_guard.py:126` `search_title` | Removes a trailing "(Series, #1)" before a search; with it, Hardcover returns boxed sets first. Used by all three scouts and the ISBN check [V `metadata_scout.py:318`, `:460`; `open_library.py:268`; `isbn_check.py:142`]. |
| `record_guard.py:86` `_SERIES_LABEL` | Drops ": Book One of the Lunar Chronicles" from a source's title before comparing. |
| `record_guard.py:88-90`, `:272` | Reads "Dungeon Crawler Carl Book 4" as series plus number. |
| `record_guard.py:100-107` | Treats "omnibus", "boxed set", "books 1-3" as not the book itself. |
| `pitches/title_match.py:53`, `:104` | A title matches with its trailing bracket removed (the check that the Librarian's title names the work id it sent, ADR-073). |
| `title_match.py:149-151`, `:215` | "the next Red Rising book" names the series, not the book (the `reader_asked` check, ADR-100). |
| `title_match.py:173-180` | Reads the label inside a stored title to learn that "Mistborn" before a colon is the series name. **This one depends on the label staying in the title.** |
| `title_match.py` on PR #295 | `without_series_label`: "(Name, #N)", also "#0.5", "#1-3" and two series in one label. |
| `mcp/server.py:1089`, `:1113`, `:1221` | Ask the catalog whether a title before a colon is another volume's title. |
| `etl/dedup_backfill.py:745-816`, `:1228`, `:1275` | The works-merge tool's "series guard": two titles that differ only by a trailing volume number are not fuzzy duplicates. |
| `etl/tag_maps.py:104` | A series name that arrived as a mood tag ("series cradle") is on a deny list. |
| `style_vocab/research.py:53-59`, `:625`; `memory.py:37-51`, `:96-135` | The style scout's identity check: series names compared after dropping filler words ("the", "saga", "trilogy"), positions allowed to differ by 1 because "long series are numbered differently from list to list". |
| `evals/cases/history.toml:36-79` | The mid-series cases (next section). |

Each row is a separate reading of series text, written for one job. None stores anything.

### What the agents are told

There is a rule, in three prompts, and no tool behind it.

- Librarian: "prefer the FIRST book of a series, or the user's NEXT unread volume if they are
  mid-series. Never a later entry they haven't reached." [V
  `agents/prompt_files/librarian.md:53-55`]. It is also told that a different volume is a
  different work id and must be fetched before it is presented [V `librarian.md:130-132`].
- Critic: recommend the first book unless the reader is mid-series; "then use
  'check_reading_history' on earlier volumes" [V `agents/prompt_files/critic.md:21-24`].
- Explorer: report the first book of a series instead of a later one [V
  `agents/prompt_files/explorer.md:18-19`].
- Analyst: nothing about series. It has one tool, the reader's trope preferences, and answers
  with tropes, styles and things to avoid [V `agents/prompt_files/analyst.md:5-13`,
  `agents/services.py:117-129`, `agents/schemas.py:8-15`].

What the tools give them:
- A candidate is `id`, `title`, `authors`, `genres`, `description`, `tropes` and read status
  [V `agents/candidates.py:68-77`]. No series, no position.
- `check_reading_history` matches the title and the author exactly [V
  `mcp/server.py:546-573`]. Asked about "Unsouled" for a reader whose import stored "Unsouled
  (Cradle, #1)", it answers "Unread" [I, from the query]. So the Critic's rule fails on
  exactly the readers who imported their history.
- `present_recommendations` refuses a pick for eight reasons (recently pitched, dismissed,
  read in the last two years, wrong title for the id and so on) [V `mcp/server.py:1042-1062`,
  `:1297-1301`]. Series order is not one of them.

So which volume comes first, and which the reader has reached, both come from the model's
memory of the series.

## Evidence that the wrong volume is offered

**What the eval cases cover** (made-up readers only):
- One persona is mid-series: `cradle_midseries` has read volumes 1 to 5 of Will Wight's
  Cradle, and the file says "The catalog has no series fields; the order comes from the books'
  publication years and descriptions" [V branch `feat/193-eval-part2`,
  `evals/personas/cradle_midseries.toml:1-4`].
- Four of the 47 cases are tagged `mid_series`, all for that persona [V eval branch
  `evals/cases/`]. Two say which volume is right: "What's the next Cradle book I should read?"
  expects Underlord (volume 6), and a follow-up after logging it expects Uncrowned (volume 7)
  [V eval branch `evals/cases/history.toml:36-73`]. A fifth case asks an audiobook listener
  which Rivers of London book comes next.
- On `main` the right volume is only a comment for a future judge [V
  `evals/cases/history.toml:42`]. On the eval branch it is a code check, `expected_titles` [V
  eval branch `src/agentic_librarian/evals/scorers.py:981-1012`].
- No scorer checks every pick for "is this a later volume than the reader has reached". The
  eval's own design says why: "`Work` has no series fields, so 'first book of the series'
  cannot be checked from data" [V
  `docs/superpowers/specs/2026-12-15-librarian-eval-suite-design.md:41`].

**What the posted results show** [R #193, comments from 2026-12-15 on]:
- No posted table or sentence reports the mid-series cases, or `expected_titles`, on their
  own. The baseline of 2026-12-16 ran before that check existed. The comparison of 2026-12-17
  names the measures that moved, and this one is not among them.
- So there is **no posted number** for "wrong volume offered". The author was told not to read
  MLflow, so none is given here.

**What is written down about series going wrong:**
- In the eval rerun of 2026-12-16, three books the reader had just read were presented again,
  "twice because `reader_asked` was set for a series the reader named" [R ADR-098,
  `docs/project_notes/decisions.md:4967-4971`].
- After a tighter prompt, the Librarian "still set `reader_asked` when the reader had only
  named a series ('What's the next Cradle book?') and presented volumes they had read" [R
  ADR-100, `decisions.md:5049-5050`]. That is the wrong volume in the backward direction: asked
  for the next book, it offered ones already read. Code now refuses those.
- Live, 2026-06-05: "A rec was book #4 of a series" [R
  `docs/superpowers/specs/2026-06-05-conversation-tuning-design.md:13-14`]. That design
  proposed series columns and deferred them.
- Live, 2026-12-11: the reply recommended Cinder and the row under it was Cress, volume 3 of
  the same series [R `docs/project_notes/bugs.md:69-73`].

**Reading.** The evidence is real and thin: one made-up persona, two cases that can see the
fault, two live incidents, and no rate. The first step of the Librarian slice is therefore a
measurement (a scorer that checks every pick), not a fix. Once the owner's labelling is done,
the existing baseline runs can also be read for `expected_titles` on the two cases, at no new
cost.

## What the sources provide

| Fact | Source | How known |
|---|---|---|
| A link type `book_series` joins a book to a series: `book_id`, `series_id`, `position` (a decimal number), `details` ("text form of position"), `featured` ("the series is featured on the book"), `compilation`. | Hardcover | [D]. `position`, `details` and `featured` also came back live [L]. |
| A `books` query can ask for the links from the book's side. This request works as written: `books(where: {title: {_eq: $t}}, order_by: {users_count: desc}, limit: 1) { id title book_series { position details featured series { id name books_count primary_books_count is_completed } } }`. | Hardcover | [L] |
| A book in a series and a sub-series has one link for each, every link with its own position. | Hardcover | [L], tables below |
| "Featured" does not mean the same thing from book to book: it is the universe list for "Guards! Guards!" and the plot line for "Ender's Shadow". | Hardcover | [L], tables below |
| For a compilation, `position` is the first book it holds and `details` is the range: "1-3" with position 1. | Hardcover | [D]; [F `test/data/scout_live/dungeon_crawler_carl.json`: a "3 Books Collection Set" at position 1.0, `compilation` true] |
| A series has its own `id`, `name`, `slug`, a primary `author_id`, `books_count`, `primary_books_count` ("main series books (excluding companions)"), `is_completed`. | Hardcover | [D]; `id`, `name`, `books_count`, `primary_books_count` and `is_completed` also [L] |
| A duplicate series points at the real one: `canonical_id` ("canonical series if duplicate"), `state` ("active, duplicate"). | Hardcover | [D]; not in the live request |
| A series can be asked for its books: `series { book_series(...) { position book { ... } } }`. Hardcover's own guide filters out compilations, partial books and merged duplicate books, and keeps one book per position "hiding unmerged duplicates". | Hardcover | [D, 2026-12-24, the guide "Getting books in a series"]; not run live |
| Hardcover can hold more than one record for a title, and one of them can carry no series: a title-equality request for "The Final Empire" returned a record with none. | Hardcover | [L] |
| A search result carries `series_names` (a list), `featured_series_position` (a number) and `featured_series` ("object containing information about the series"). | Hardcover | [D]. The first two also [F, all eight files in `test/data/scout_live/`]. |
| In 53 recorded search results: 35 name a series, none names two, 2 name a series with no position, none has a half position. | Hardcover | [F `test/data/scout_live/`, recorded 2026-12-11] |
| Hardcover's own names vary: one response holds "The Bloodsworn Saga" (the boxed set) and "Bloodsworn Saga" (the first book). | Hardcover | [F `test/data/scout_live/the_shadow_of_the_gods.json`] |
| What is inside `featured_series`. | Hardcover | **Not verified**, and no longer needed: the design reads the links, not the search result. |
| The request limit. | Hardcover | **[A].** The narrator repair paces itself at one request a second, "60 a minute" [V `etl/narrator_repair.py:70-72`]. |
| A work record can carry a link to a series record, with a position: `series: [{"series": {"key": "/series/OL339711L"}, "position": "8"}]`. The series record gives the name: `/series/OL339711L.json` answers `{"name": "Discworld", "seed_count": 41, ...}`. "Guards! Guards!" (work OL453735W) has one; "Fourth Wing" has one at position 1. | Open Library | [L] |
| Coverage is partial. "The Final Empire" has no such link on its work. Its edition has free text, `series: ["The Mistborn Saga #1"]`, and the work's subjects include `series:The Mistborn Saga`. So series comes in three shapes. | Open Library | [L] |
| What the scout reads today. | Open Library | None of the three: it asks the search for five fields [V `open_library.py:90`] and reads editions for ISBN, pages, date and description [V `open_library.py:290-304`]. No series is in the recorded responses [F `test/data/open_library/`]. |
| Series data. | Google Books | **Not verified.** None is read today, and none is in the recorded responses: their `volumeInfo` keys are title, subtitle, authors, date, identifiers, page count, language, categories [F `test/data/scout_live/`]. The record guard says "Google Books gives no series data" [V `record_guard.py:48`]. Remembered, not checked [A]: a `volumeInfo.seriesInfo` with a display number and an internal series id, and no series name. It could not be checked on 2026-12-24 (every unauthenticated request answered 429). |
| A series label. | The reader's import | Present in the title cell of a Goodreads export [R #285: 22 pairs]. Other apps' exports: not checked. |

**What Hardcover returned on 2026-12-24** [L]:

| Book | Series | Size as returned | Position | Marked "featured" |
|---|---|---|---|---|
| Guards! Guards! (book 446212) | Discworld (series 1018) | 41 main books | 8 | yes |
| | Discworld - Ankh-Morpork City Watch (series 11094) | 8 main books | 1 | no |
| Ender's Shadow | The Shadow Series | 6 | 1 | yes |
| | Enderverse: Publication Order | 17 | 5 | no |
| | The Enderverse | 16 main books | 7 | no |
| Fourth Wing | The Empyrean | | 1 | yes |
| Best Served Cold | First Law World | | 4 | yes |

The sizes are as the check reported them. Three were reported as main-book counts; for the
other two the check gave one number without saying which count it was. "Best Served Cold" is
in no smaller series. Ender's Shadow shows a second thing: one universe can have two lists
with two numberings (5 and 7).

**What this means.**
- Hardcover is the main source. It has what the design needs: an id that survives a rename, a
  decimal position, a text position for ranges, a size, and a flag for compilations. Its
  "featured" mark is not a rule to build on.
- The search result is not enough on its own: it gives names with no ids, and one position
  without saying which name it belongs to. The book request must ask for the links.
- A Hardcover record with no series is "no answer", not "in no series". The scout already says
  so in a comment [V `metadata_scout.py:431`].
- Open Library holds series for some books, in three shapes. It is good enough to be a second
  opinion and too patchy to be the main source.
- Google Books is unknown.

**First build step: checks with the app's keys**, before any code depends on them. The repo
has a script for live checks (`scripts/scout_smoke.py`).
1. Google Books: does a volume carry series data, and is there a series name? If only a number
   and an opaque id, it can confirm a position and nothing else.
2. Hardcover: the series-side request that "Whether a series' order matters" uses, and the
   `compilation` and `canonical_id` fields, which the live request did not ask for.
3. Hardcover: the same `book_series` block inside the scout's own request, which finds the
   book by id [V `metadata_scout.py:541`]. The live check found it by title [I: the block is
   the same on both].

## Goals

1. Every series a work is in is stored as data, each with its position: from Hardcover first,
   checked against the title label where there is one, with Open Library asked when the two
   disagree.
2. One series is one row, whatever its spellings, and can be renamed or merged in one place.
3. No existing table gains a column, and no existing operator tool has to change to keep
   working.
4. The Librarian's tools know the reader's next unread volume in each series and refuse a
   later one as a pick. The Librarian's instruction gets shorter (#259).
5. Two works at the same place in the same series by the same author are found and offered
   for merging.
6. The app can show "Book 2 of The Empyrean", and titles can then be bare.
7. Each slice ships and is measured on its own.

## Non-goals

- A series page, browsing by series, or sorting the library by series.
- Telling the reader a new volume is out.
- Open Library or Google Books as a general source of series. They are asked only to settle a
  disagreement.
- Storing Hardcover's book id or its alternative titles (question 10).
- Changing a stored title to the source's own title, or removing subtitles ("First Lie Wins: A
  Novel").
- The command-line Claude backend and the one-shot pipeline; this is about web chat.

## Anti-goals (a failure even if it works)

- Two works are joined, or one is returned in place of the other, on series position alone.
- A reader is refused a book they asked for by name.
- A reader who starts Discworld is told to read 41 books in order.
- A pick is refused because its reason mentions a later book. The rule is on picks, not text.
- A series name match joins two authors' different series.
- A title loses its label before the series is stored and visible, so the text is lost.
- Every lookup gets slower because some lookups need a second opinion.
- An agent decides afresh, each turn, whether a series' order matters.
- The Librarian's instruction grows.

## Constraints

- **(owner)** After PR #295 and the merge of the 22 pairs; needed for neither (#300).
- **(owner)** Standalone books have no series; half positions and omnibus volumes need care;
  the series itself can be named differently by region (#300 comment).
- The backfill changes prod data, so it is plan, report, apply, with the owner's go-ahead
  (`CLAUDE.md` rules 6 and 7; #300 question 4).
- A tool that may run against a database that has not had the migration must not name what
  the migration adds (`CLAUDE.md` rule 11).
- No database session is open during a network call (ADR-059).
- A deploy whose migration is ahead of the database refuses to start, so prod is migrated
  before the PR merges (ADR-058) [R `docs/runbooks/to-read-rollout.md`].
- No new dependency: this is two tables, two parsers and comparisons.

## The data model

### Three options

**A. A `series` table and a `work_series` link table (chosen).** One row per series; one row
per book-in-series, holding the position.

**B. Two columns on `works`:** `series_name` and `series_position`. This is what the June
design proposed and deferred [R `2026-06-05-conversation-tuning-design.md:98-102`].

**C. One JSON column on `works`:** a list such as
`[{"name": "The Empyrean", "position": 2}]`.

| Question | A: tables | B: two columns | C: JSON column |
|---|---|---|---|
| A book in several series | One link row each. | Not possible. | Possible. |
| Positions 0.5, and ranges (omnibus 1-3) | Decimal `position`, optional `position_end`, the source's text kept. | One decimal; a range does not fit. | Anything fits, and nothing is checked. |
| "The Empyrean" / "Empyrean" | One row; the name is display only. | The spelling is copied onto every book, so every book must be compared and fixed. | Same as B. |
| "Rivers of London" / "Peter Grant" | One row when both come from Hardcover (one id). Else two rows until merged once. | Two strings forever, unless every row is rewritten. | Same as B. |
| Renaming a series | Update one row. | Update every book's row. | Rewrite every book's JSON. |
| Merging two series | Re-point link rows, delete one row. | A bulk rename. | A bulk rewrite. |
| "Order does not matter" for one series | One flag on one row. | A flag copied onto every book. | Same as B. |
| What works-merge must do | One new step (below). | Choose which of two differing values wins. | Merge two lists by hand-written rules. |
| "All books of a series, in order" | An indexed query. | A query on a text column. | A JSON query. |
| Existing tools (rule 11) | Nothing changes: no column is added to an existing table. | Every load of a work names the new columns. They must be deferred, as `metadata_source` is [V `db/models.py:109-119`], and each gate tool re-checked. | Same as B. |
| Size of the change | Two tables, two models, one writer module. | Smallest. | Small. |

**Why A.** The authors table shows what B and C cost. Authors are unique on the lower-cased
name only, so spelling variants became separate rows: 4 pairs today [R #285], 54 combined
credits earlier, and a repair tool of 1,149 lines with its own ADR to clean them (ADR-082) [V
`etl/author_credit_repair.py`]. B and C would put a series name on every book with no row to
repair. A also keeps `works` untouched, which is the cheapest way to obey rule 11. Its cost is
one more join, at 1,200 works. The live data adds a reason: "Guards! Guards!" is in two series
and "Ender's Shadow" in three [L], and B cannot hold that.

### Sketch of A

```text
series
  id                   uuid, primary key
  name                 text, as shown to readers
  match_key            text, the folded name (see "The matching rule")
  alias_keys           text[], other folded names that mean this series
  hardcover_series_id  integer or null; unique when set
  main_books_count     integer or null     Hardcover's count of main books; null = not known
  order_matters        boolean, default true
  order_decided_by     'data' | 'scout' | 'owner', or null
                       null = no decision in force: not asked yet, or waiting for the
                       owner's ruling. order_matters is then true.
  order_decided_at     timestamp or null
  order_reason         text or null        one line
  order_evidence       jsonb or null       what each decider said. data: the counts. scout:
                                           its answer and reason, model, prompt version,
                                           searches run. Catalog and web data only.
  created_at

work_series
  work_id        -> works.id
  series_id      -> series.id
  position       numeric(7,2) or null   1, 2, 0.5; null = in the series, place unknown
  position_end   numeric(7,2) or null   set for a volume that holds several: 1 and 3 for "1-3"
  position_text  text or null           as the source wrote it
  is_compilation boolean
  source         'hardcover' | 'open_library' | 'title_label' | 'operator'
  agreed_with    text or null           set when a disagreement was settled by a second source:
                                        that source's name
  created_at
  primary key (work_id, series_id); index on (series_id, position)
```

Notes:
- **A work may have any number of links**, one per series. The key is the pair (work,
  series), so "Guards! Guards!" is Discworld #8 and City Watch #1 at once.
- **No "main series" column.** The first draft had one (`is_primary`, at most one per work).
  It is removed: no rule may pick one series for a book, because the live data shows no
  source marks the right one. Which series is shown first is worked out when the page is
  read (the smallest first), so no data records it.
- Hardcover's "featured" mark is not stored. No rule reads it. It stays in the backfill
  report's recorded answers.
- `main_books_count` is what "smallest series" means, on screen and in "Whether a series'
  order matters". Where it is not known, the number of main volumes the catalog links is
  used.
- `numeric`, not a float: positions are compared for equality.
- No uniqueness on (series, position). Two works may share a position before they are
  merged, and that is what the duplicate check looks for.
- No `ON DELETE` action on either foreign key. This is the house rule: a dependent row is
  removed only by a tool that names it in its plan (ADR-082).
- **No relationship from `Work` to the new tables in the ORM.** The works-merge tool deletes
  a work with `session.delete`, and the ORM then loads every collection declared on `Work`.
  That has already failed once against a pre-migration database, for `Work.suggestions` [V
  `etl/dedup_backfill.py:2583-2591`]. A relationship from `Work` to `work_series` would repeat
  it. The relationship is declared on the link model only.
- No "this book is a standalone" flag. No link means "not known to be in a series".
  Hardcover's empty answer is recorded in the backfill report, not in the database. This
  matters more than the first draft knew: Hardcover has records with no series for books
  that are in one [L].
- A link with `agreed_with` set, or with source `operator`, is not changed by a later scout.

### What merging two series costs

The person repairs share their machinery in `etl/merge_repair.py`: the refusals, the report
hash, the SHA-256 pin, the gate [V `merge_repair.py:1-17`]. A series merge reuses that and is
simpler than an author merge, because a series has no style data to carry:
- re-point the loser's links to the survivor; where the survivor already links that work,
  keep the survivor's link and drop the loser's; where the two give one work different
  positions, refuse and leave it to the operator;
- add the loser's `match_key` to the survivor's `alias_keys`, so the old name resolves to the
  survivor from then on;
- give the survivor the loser's Hardcover id if it has none; if both have one and they
  differ, refuse (Hardcover says they are two series) unless the operator names the pair;
- the survivor keeps its own order decision, unless only the loser's was made by the owner;
- delete the loser.

**(call)** It is a class of the backfill tool, not a tool of its own. It should be about a
third the size of the narrator repair [I].

### What works-merge must do with series links

One new step in the merge of a cluster, between contributors and the deletion of the losing
works [V `etl/dedup_backfill.py:1747-1797`]. Each series is handled on its own:
- a loser's link to a series the survivor is not in: copied to the survivor;
- the same series at the same position: the loser's link is dropped;
- **the same series at different positions: the cluster is not merged.** Two works at
  positions 1 and 2 of one series are two books. The cluster is listed for the operator. This
  makes series data a safety check on every later works merge.

Each operation is planned by id, shown in the report and tagged like the tool's other
operations, so a link added between the dry run and the apply refuses the apply.

### The migration, and rule 11

One new Alembic revision on the current head: create the two tables, their indexes and
checks. No existing table changes and no data moves. The downgrade drops both. Order: back up,
migrate prod, merge the PR, deploy (ADR-058). Between the migration and the deploy the old
code runs against two tables it never reads.

Tools that can meet a database without the new tables, and how each stays safe:

| Tool | Why it could run before the migration | How the new tables stay out |
|---|---|---|
| Works merge: `scripts/clean_catalog.py --merge-works`, `--merge-works-apply`, `--promote-pair` (`etl/dedup_backfill.py`) | It merges the 22 pairs before this migration, and is the only existing tool that gains series statements. | It reads and writes the two tables as Core tables with explicit columns, only after a check that they exist, as it already does for `to_read` [V `dedup_backfill.py:116-127`]. It never imports the new models. A fixture test drops both tables and runs plan and apply. |
| The dedup gate: `clean_catalog.py --dedup-for-constraints` (same module) | A gate by design. | It deletes author, narrator and edition rows, never a work. No series statement is added. |
| Author repair (`scripts/repair_author_credits.py`), for the 4 author pairs | Runs before this migration. | `series` has no author column, so merging two authors touches nothing here. This is why a series is tied to an author through its books, not by a foreign key. |
| Narrator repair, ISBN repair, format cleanup, justification cleanup, style re-scout and rollback, style and trope vocabulary tools | Any may be run from a newer checkout. | None deletes a work or reads series. They keep working because no existing table gains a column and no existing model gains a relationship. The new module states this, and a test asserts that deleting a `Work` emits no statement naming the new tables. |
| The eval snapshot (`evals/tables.py`) | It copies a fixed list of catalog tables and refuses when prod and the repo's schema disagree [R #193, 2026-12-15]. | Both tables are added to `CATALOG_TABLES` [V `evals/tables.py:11`] in the same PR. A snapshot taken before the migration is not compared with one taken after, which is already the rule. |
| The series backfill (new) | It does not: it needs the tables. | It runs at head and says so in its module comment, as the narrator repair does [V `narrator_repair.py:84-85`]. |

## The matching rule for series names

Decided here, before the first write.

**R1. A Hardcover series id is the identity.** Two links with the same id are the same series,
whatever the names. When Hardcover marks a series as a duplicate of another (`canonical_id`
[D]), the canonical id is the one stored. The name is display text, taken from Hardcover at
the first write and not changed by later scouts.

**R2. A series with no id is identified by its folded name within one author's books.** It
matches an existing row only when both are true:
- the keys are equal, or the key is in the row's `alias_keys`; and
- that row already holds a work that shares an author with the work being linked (authors
  compared by PR #295's name fold).

**R3. The key.** The name folded as titles are (`fold_title`: lower case, accents and
punctuation removed, "&" read as "and", one leading article dropped [V
`pitches/title_match.py:81-89`]), then one trailing word dropped if it is one of: series,
saga, trilogy, duology, quartet, cycle, books, novels, and only if something is left.

| Name | Key |
|---|---|
| "The Empyrean", "Empyrean" | empyrean |
| "The Bloodsworn Saga", "Bloodsworn Saga" | bloodsworn |
| "Cradle", "Cradle Series" | cradle |
| "Saga" | saga |
| "The First Law", "First Law World" | first law; first law world (two series) |
| "Rivers of London", "Peter Grant" | rivers of london; peter grant (no match, by design) |
| "Discworld", "Discworld - Ankh-Morpork City Watch" | discworld; discworld ankh morpork city watch (two series) |

**R4. Adoption.** When a Hardcover series arrives, no row has its id, and R2 finds a row with
no id, that row takes the id and Hardcover's name. Its old key goes into `alias_keys`. So a
series first seen in a label and later met in Hardcover stays one row.

**R5. Otherwise a new row.** No edit distance, no "one name's words inside the other's", no
embeddings. The catalog was burned by loose matching before (#70), and ADR-082 refused
catalog-wide fuzzy matching of authors for the same reason.

**R6. Names never match across authors.** Two authors' series both called "Legacy" are two
rows. A series written by several authors has one Hardcover id, so R1 covers it.

**R7. Two names for one series** ("Rivers of London" / "Peter Grant") are one row when both
come from Hardcover (R1). When one comes from a label, there are two rows until the operator
merges them once; the merge records the alias. The backfill report lists the likely cases
(see "When Hardcover and the label disagree").

**R8. Concurrency.** Creating a series takes a transaction-scoped advisory lock on its key, as
creating a work does [V `two_phase.py:186-192`], and the unique index on the Hardcover id is
the backstop, recovered by re-reading as authors are [V `etl/persist.py:333-342`].

**The same key is used to compare sources.** A label's series, Hardcover's and Open Library's
are "the same series" when their keys are equal, or when the key is one of the row's
`alias_keys`.

Why the id and not the name: authors had no source id to key on, and names were all there
was. Series have one. A name rule decides only the leftover cases, and inside one author's
books a wrong match is rare and easy to see.

Named limits:
- A book Hardcover does not know, with a label spelled unlike the catalog's row, makes a
  second row (R7). The backfill report lists such rows; the operator merges them.
- An author with a series and a sub-series whose names differ only by a dropped word
  ("Mistborn" and "The Mistborn Saga") get one row from labels. The positions then disagree
  for some books, and the report lists the disagreement.
- A label rarely uses a sub-series' long name. "(City Watch, #1)" does not match "Discworld -
  Ankh-Morpork City Watch" [L for the name], so it is treated as another series and goes to
  the second opinion below.

## Where series is written

One new module is the only writer of the two tables, as `style_vocab/service.py` is for style
rows. Everything below goes through it.

1. **The Hardcover scout.** The book request [V `metadata_scout.py:507-578`] also asks for
   every series link of the book: `book_series { position details featured series { id name
   books_count primary_books_count is_completed } }` [L], plus the `compilation` flag on the
   link and the series' `canonical_id` [D; first build step]. It is the same request, so
   there is no extra call. If Hardcover answers that request with an error, it is sent once
   more without the series part, as the audiobook fields already are [V
   `metadata_scout.py:570-576`]. A change at Hardcover then costs the series data, not the
   whole record.
2. **The scout's result** gains one key: the list of links, all of them, not one chosen
   series. The two search-result keys the record guard reads stay as they are.
3. **The merge of the scouts' records** [V `metadata_scout.py:882-1016`] takes the links from
   the first record the guard accepted that has the key. A refused record contributes nothing,
   as now [V `metadata_scout.py:913-925`]. The merge also keeps Open Library's work key, which
   the scout returns [V `open_library.py:294`] and the merge drops today.
4. **The title label.** A parser next to `without_series_label` returns each entry of a label
   as name, position and range. "(Discworld, #8; City Watch, #1)" gives two entries. The fast
   pass adds the entries to the row it persists.
5. **The comparison.** Each label entry is compared with Hardcover's links. On a
   disagreement a second opinion is asked for (next section). The outcome is a list of links
   to write, or "write none for this book".
6. **Persist** [V `etl/persist.py:269`], once the work exists, writes that list:
   - Hardcover gave links and nothing was in dispute: all of them are written, with source
     `hardcover`.
   - Hardcover gave none, or does not know the book: the label's entries are written with
     source `title_label`.
   - A disagreement was settled: what the next section says.
   - Neither source has a series, or a disagreement was not settled: nothing is written.
7. **A new series row is created with no order decision.** The decision is asked for
   afterwards (see "Whether a series' order matters").
8. **A later pass never removes a link because it did not see one.** The deep pass has no
   Hardcover scout [V `orchestration/definitions.py:41-50`] and leaves links alone. A later
   Hardcover answer adds missing links and upgrades a label link to a Hardcover one (R4). It
   does not change the position on an existing Hardcover link, a settled link (`agreed_with`
   set) or an operator link; the backfill's dry run reports such drift for a person to
   decide. An existing edition's date is protected the same way [V `persist.py:167-168`].
9. **A lookup that finds an existing work writes nothing**, as today [V
   `two_phase.py:151-154`]. Existing works get their links from the backfill.

### When Hardcover and the label disagree

**(owner)** "A disagreement should probably trigger looking for other sources." And, on the
two-of-three rule: "Ok, I like that." The finer points below are the author's **(call)**:
what exactly counts as a disagreement, how Open Library's three shapes are read, and a label
with two entries.

Each entry of the label is compared with Hardcover's links for the same book, by key (R3).

**A disagreement is one of two things:**
- *Another position.* Hardcover has the label's series at a different position. Label
  "(Cradle, #3)", Hardcover Cradle #4.
- *Another series.* Hardcover lists one or more series for the book, and none of them is the
  label's. Label "(Rivers of London, #1)", Hardcover "Peter Grant" #1 only.

**Not a disagreement:**
- The label names one of several series Hardcover lists, at the same position. Label
  "(Discworld, #8)"; Hardcover has Discworld #8 and City Watch #1 [L]. Both of Hardcover's
  links are stored.
- The names differ only by what the key drops ("The Empyrean" / "Empyrean").
- One side has the series with no position and the other has a position. The position is
  taken.
- One position written two ways: "#1" and 1.0; "#1-3" and position 1 with details "1-3".
- Hardcover has no record, or a record with no series. That is "no answer", not "in no
  series" [L; V `metadata_scout.py:431`]. The label is used alone.
- The title has no label. Hardcover's links are stored.

**On a disagreement, Open Library is asked about that book.** Its answer comes in three
shapes [L], used in this order:
1. *A link on the work record*, with the series record's name: a series and a position.
2. *Free text on an edition* ("The Mistborn Saga #1"): a series and a position, read with the
   label parser. Only from an edition whose title is this book's, by the scout's existing
   edition rule [V `open_library.py:321-358`], because Open Library files omnibus editions
   under the novel [V `open_library.py:299-300`].
3. *A subject on the work* ("series:The Mistborn Saga"): a series with no position. It can
   settle "another series". It cannot settle "another position".

Google Books is asked too if the first build step finds it usable. If it gives only a number
and an opaque id [A], it can vote on a position and not on a series.

**Then two of three decide.**

| The dispute | What Open Library says | What is stored | Listed in the report as |
|---|---|---|---|
| Another position | The series, at Hardcover's position | All of Hardcover's links | label outvoted |
| Another position | The series, at the label's position | All of Hardcover's links, but this series at the label's position (source `title_label`, `agreed_with` `open_library`) | Hardcover outvoted |
| Another series | One of Hardcover's series (at Hardcover's position, when it gives one) | All of Hardcover's links. Not the label's entry. | label outvoted |
| Another series | The label's series (at the label's position, when it gives one) | All of Hardcover's links, and the label's entry as one more series (source `title_label`, `agreed_with` `open_library`) | possible second name for one series (R7) |
| Either | No series for the book, or one that agrees with neither | **Nothing for that book** | no two agree: for the owner |
| Either | No answer: the request failed, was paused or was skipped | Nothing for that book, for now | not settled: the next dry run asks again |

Notes on the table:
- "Nothing for that book" means none of its links, Hardcover's undisputed ones included. A
  dispute that nobody can settle is also a sign that one record may be the wrong book. The
  book is then treated as every book is today, with no series, until the owner rules.
- The owner rules in the operator's file (see "The backfill"): one line per book that says
  "take Hardcover's", "take the label's", or gives the links.
- In the fourth row both sets are stored because nothing contradicts Hardcover: a book can be
  in several series. If the two are really one series under two names, the report line is
  where the owner sees it, and one series merge fixes every book.
- A failed Open Library request is never read as "Open Library has no series".
- **A label with two entries** is rare. Each entry is compared on its own. If one entry
  agrees with Hardcover, the two sources already agree about the book, so Hardcover's other
  links are stored whatever happens to the second entry. The second entry is settled by the
  table, and "nothing for that book" then means "nothing for that series".

**In a live lookup, what this costs.** A lookup must not get slower for every book, and it
does not:
- A chat lookup usually has a bare title [V `mcp/server.py:1749-1784`]. With no label there
  is nothing to compare, and no request is added.
- Hardcover's links arrive in the request the scout already makes. No request is added.
- Only a lookup whose label disagrees with Hardcover asks Open Library, and in practice that
  is an import row: two more requests, the work record and the series record. The scout has
  already searched Open Library for that book in the same pass. It returns the work key and
  has fetched the editions [V `open_library.py:290-294`], so its result can also carry the
  chosen edition's series text at no extra request [I]. Import rows are background tasks [V
  `imports/worker.py:1-6`], so no reader is waiting.
- The requests go through Open Library's gate: paced, and a request that would wait more than
  two seconds for its turn is not sent [V `open_library.py:31-33`, `:79`].
- They are made after the scouts answer and before the write session opens, where the
  embeddings are warmed today [V `two_phase.py:183`]. No session is open (ADR-059).
- If Open Library does not answer, or no two agree, no series is written for that book. A
  line is logged with a count, and the next backfill dry run finds the book (its planned
  links differ from its stored ones) and settles it or lists it.

### Titles

- **Until the display slice ships, nothing about titles changes.** The import keeps storing
  the label. #300 says why: before series is stored, removing the label loses the text.
- **With the display slice, a new work's title is stored bare** when its label was parsed and
  the stored links include that series. If the label named a series that was not stored (a
  disagreement the label lost, or one not settled), the title is kept as written. A title
  whose label means "not the whole of it" is also kept: "Saga (Saga, #2)", "Mistborn
  (Mistborn, #1-3)" [V branch `fix/285-catalog-match`, `title_match.py:118-151`].
- **Titles already stored** change through the backfill tool, as their own tagged operation
  in a reviewed report. A title is changed only when the work has the matching link and no
  other work by the same author already has the bare title. `import_rows.raw_title`, the
  reader's own upload, is never changed.
- **Three things read the label from a stored title today and must be fed from series data
  first**, or they get worse when titles become bare:
  1. the `reader_asked` check learns "this word before the colon is a series name" from the
     label [V `title_match.py:173-180`]; it will read the names of every series the work is
     in;
  2. the library search matches the title's text, so "Empyrean" finds the books only because
     the label is in the title [V `api/main.py:212-238`];
  3. the "because you loved X" line on a card looks X up among the reader's history titles by
     exact lower-cased text [V `pitches/service.py:417-424`]. A changed title makes the stored
     X stop matching, and the line disappears without an error. The merge of the 22 pairs has
     the same effect on any reason that names a losing title; that is worth a check before
     that merge.

## Whether a series' order matters

**(owner)** A flag on the series row, yes. He then asked: "what about the multi-series set up
talked about earlier, since this is a series attribute, we could have a conflict then? Also,
how do we determine whether order matters?" The answers below were posted on PR #302 and he
agreed to them; his words are quoted where they settle a point. The thresholds and the
storage details are the author's **(call)**.

### No conflict: each series answers for itself

The flag is on the series row, and each of a book's series is checked on its own. A book is
held back as a pick when it is too far on in **any** of its series whose order matters. A
series whose order does not matter never objects. **(owner)** "So it's an OR as opposed to an
AND, that makes sense. I agree with that setup to make sure we don't offer out of order."

A worked example, for a reader who has read no Discworld and no Ender book. It assumes the
flags come out as the next part intends: the universe lists off, the smaller series on.

| Book | In the universe list (order does not matter) | In its smaller series (order matters) | Outcome | Positions |
|---|---|---|---|---|
| Guards! Guards! | Discworld #8: no objection | City Watch #1: the reader's next | may be offered | [L] |
| Ender's Shadow | the two Enderverse lists, #5 and #7: no objection | The Shadow Series #1: the reader's next | may be offered | [L] |
| Men at Arms | Discworld #15: no objection | City Watch #2: one past the reader's next | held back; "Guards! Guards!" is the one to offer | [A], illustrative |
| Mort | Discworld #4: no objection | Death #1: the reader's next | may be offered | [A], illustrative |

One consequence to know about. "Mort" is allowed because Discworld's flag is off, not because
it opens the Death books. Being volume 1 of one series does not excuse being far on in
another whose order matters. (The first draft had that excuse. It is removed: it would turn
the OR into an AND.) So a universe list that is wrongly left at "order matters" causes wrong
refusals, which is why the next part matters.

### How the flag is set

**(owner)** "a scout is the proper agent to use for series order determination. Your
mulit-pronged approach is good." Three parts: a rule from the data, a one-time question to a
scout, and the owner's ruling. Every series is put to the first two, once. A new series row
starts with no decision, and that counts as "order matters".

| The data rule (a) says | The scout (b) says | Flag in force | Decided by | Listed for the owner's ruling |
|---|---|---|---|---|
| universe list | order does not matter | order does not matter | `data` | no |
| universe list | order matters | order matters | nobody yet | **yes: they disagree** |
| nothing | order does not matter | order does not matter | `scout` | no |
| nothing | order matters | order matters | `scout` | no |
| either | unsure | order matters | nobody yet | **yes: the scout is unsure** |
| either | no valid answer (an outage, a reply outside the shape) | order matters | nobody yet | no; asked again by the next run |

**(owner)** Disagreements and unsure answers go to him, not to a second model: "It might be
easiest to start with me and see how many we get before we add another discriminator and the
effort that goes into it." So no discriminator is built now. One can be added later, in the
pattern the trope and style vocabularies already use, if the number of rulings makes it worth
the effort. The first order report shows how many there are.

**(a) The data rule: is it a universe list?** Run once per series that has a Hardcover id.
1. Ask Hardcover for the series' books: each book's position, and each book's other series
   with their positions and sizes. This is the series-side request [D, 2026-12-24]; it has
   not been run live and is in the first build step.
2. Take the series' main volumes: a whole-number position of 1 or more, not a compilation,
   one book per position.
3. A main volume **sits in a smaller series** when it is also a main volume of another series
   that has fewer main books (`primary_books_count`).
4. The series is a universe list when it has **at least four** main volumes and **more than
   half** of them sit in a smaller series. The rule then says "universe list", with the
   counts as its reason ("N of M main volumes are in smaller series").
5. Otherwise the rule says nothing.

The two numbers are the author's **(call)**; unit tests pin them. "Guards! Guards!" counts
towards Discworld by this test (41 main books against 8) and "Ender's Shadow" towards both
Enderverse lists [L]. Whether more than half of each list's books do has not been checked
[I: expected].

What the rule gets wrong:
- **It cannot see a loose series with no sub-series.** Poirot is the document's own example
  [A: how Hardcover lists Poirot was not checked]. That is what the scout is for.
- **It depends on Hardcover having entered the sub-series.** A universe whose plot lines are
  missing there looks like one long series, and the rule says nothing.
- **An umbrella whose parts must themselves be read in order.** A long saga entered as one
  list of sixteen and as five trilogies in sequence [A, illustrative: Realm of the Elderlings]
  would be called a universe list, and each trilogy would then be checked alone. The opener
  of the fourth trilogy could be offered to a reader who has read nothing. The scout's answer
  is the check on this: if it says "order matters", the two disagree and the owner rules.
- **Two numberings of the same books.** Publication order and story order as two series of
  the same size [A, illustrative: Narnia]. Neither is smaller, so the rule passes over both,
  and each would then refuse the other's first book. The backfill report lists pairs of
  series that share most of their books so the owner can switch one off.
- A series with no Hardcover id cannot be tested. The rule says nothing for it.

If the first build step finds the series-side request unusable, the rule runs on the
catalog's own links instead, in the backfill's plan. Its verdict then depends on which of a
series' books the catalog holds, which is weaker.

**(b) A one-time question to a scout.**
- *Who is asked:* the grounded model that already scouts a book's tropes, through the same
  call with an enforced answer shape [V `scouts/metadata_scout.py:808-831`,
  `scouts/grounded_llm.py:444-464`]. A web search is offered, not required.
- *When:* once per series, whatever the data rule said, so that the two can be compared. For
  existing series, in the backfill. For a series first stored by a lookup, in a task of its
  own requested after the pass that created the row, the way the style scout is requested [V
  `enrichment/two_phase.py:103-117`]. The fast pass stays free of model calls [V
  `orchestration/definitions.py:30-33`], and no session is open during the call.
- *What it is shown:* the series name, its author, and the titles and positions known. Not
  the data rule's verdict, so its answer is its own.
- *What it answers:* order matters, order does not matter, or unsure; and one line of reason.
- *What is stored:* its answer and reason, when, and the evidence (model, prompt version,
  searches run and sources, as the call reports them [V `grounded_llm.py:55-79`]). They are
  stored even when no decision comes of them, so the series is not asked twice and the owner
  sees both answers when he rules.
- *No valid answer* stores nothing. The series is asked again by the next run.
- *Its accuracy is untested.* The first build measures it before anything depends on it:
  1. the order report (see "The backfill") lists every series set to "order does not
     matter", with who decided and the reason;
  2. the owner reads that list before the Librarian slice uses the flag, and strikes the
     wrong ones (each strike is an owner decision);
  3. the report also carries a sample of 20 series the scout marked "order matters", for the
     other direction **(call)**;
  4. the numbers reported: how many the scout marked each way, how often it disagreed with
     the data rule, how often it was unsure, and how many of its answers the owner reversed.

**(c) The owner's ruling.** One command sets the flag for a series, with a reason. It settles
a listed series, and it overrides any earlier decision. An owner decision is never changed by
(a) or (b).

**The stored-judgement pattern this copies.** The trope and style vocabularies already keep a
judgement with its source on the row it is about: `decided_by` ("discriminator" or "owner";
styles also "seed"), `decided_at` and a one-line `reason` [V `db/models.py:175`, `:204-206`,
`:637`, `:687-689`], held to those values by database checks [V `db/models.py:185`,
`:730-732`]. One module is the only writer [V `trope_vocab/service.py:3-6`]. The model may
decide only rows nobody has decided, and the owner may undo it [V
`trope_vocab/service.py:450-452`, `:487-489`]. What the model searched is kept as `evidence`
[V `db/models.py:1002-1004`], and the style scout's record keeps whether a search ran, the
queries and the prompt versions [V `db/models.py:855-856`, `:875-879`]. The series flag uses
the same columns and the same rules, with `data` as one more decider. Those vocabularies also
have a discriminator: a second model that rules on a proposal from web evidence, and defers
when a check fails [V `trope_vocab/discriminator.py:1-16`]. That is the part not built here
for now; the owner rules instead.

**(call)** Not copied: the append-only decision log those vocabularies also have [V
`db/models.py:982-988`]. It would be a third table for a flag that changes perhaps twice. The
row keeps what each decider last said in `order_evidence`, so an owner's ruling does not
erase the scout's answer. What is not kept is the history of changes; the reports hold that.
If the owner wants it in the database, it is one table in the same pattern.

### Who does what, and why the answer is stored

- **The Analyst** reports where the reader stands in each series they have started. It reads
  this from a tool; it does not work it out.
- **The Critic** checks picks against it, from fields on each candidate.
- **The presenting tool** enforces the rule from the data, whatever the agents said.

Details are in "Slice (b)". None of the three decides whether order matters; a scout does
that once, when the series is stored (**(owner)** agreed on PR #302). The answer is a fact
about the series, so it should be the same on every turn, and a model asked afresh each time
would sometimes change its mind. Asking each turn would also cost tokens on every turn, for
every series in play. And words have already been tried: three agents are told the series
rule in their prompts today, and a later volume still gets offered ("What the agents are
told", "Evidence that the wrong volume is offered"). A stored flag that a tool enforces does
not depend on the model remembering.

## The backfill

An operator tool in the house style, modelled on the narrator repair, which already asks
Hardcover in a dry run and applies from the recorded answers [V
`etl/narrator_repair.py:33-41`, `:74-82`].

It writes three reports, each with its own dry run, review and apply: **links** first, then
**order flags**, then **titles** (in the display slice).

### The links report

**Plan (dry run).** In a read-only transaction it reads every work's id, title and
Author-credited names, with explicit columns. It closes the transaction. Then:
1. It asks the Hardcover scout about each work, paced at one request a second. The record
   guard must accept each record.
2. It compares each label with Hardcover's links and prints how many books disagree.
3. For those books only, it asks Open Library (and Google Books, if usable).

Every answer is recorded in the report's inputs.

**How a work is classified: by structure only** (rule 7).
- Hardcover has a record the guard accepts, and it lists series links.
- Hardcover has a record and lists none.
- Hardcover has no record, or the guard refuses it.
- The stored title ends in a label the parser accepts (a property of the text).
- For a work with both links and a label: each label entry agrees, or disagrees in one of the
  two ways defined above (a comparison of keys and numbers).

No sometimes-filled column decides anything: not `metadata_source`, not `deep_enriched_at`,
not the description. The style scout's stored note also states a series, but it is a model's
text and exists for some works only. It is shown beside each planned link as a cross-check
("the note agrees" / "the note says otherwise") and never causes a write or a vote.

**Operations**, each a tagged token naming its rows by id:
- `create_series` (key, name, Hardcover id or none, size);
- `adopt_series` (an id-less row takes a Hardcover id);
- `link` (work, series, position, range, source, the source that agreed if any);
- `merge_series` (only pairs the operator named, or two id-less rows with one key and a shared
  author);
- `retitle` (work, old title, new title), planned only with `--retitle`, in the display slice.

**Report-only lists**, for the owner's eye:
- every disagreement between a label and Hardcover, with what each source said and the
  outcome: label outvoted; Hardcover outvoted; possible second name for one series; no two
  agree (nothing stored); not settled (Open Library did not answer);
- works at the same main-volume position of the same series with a shared author (duplicate
  candidates; see the identity slice);
- pairs of series that share most of their books (two numberings, or a duplicate);
- works that resolve to one Hardcover book id (question 10);
- a stored link's position differs from Hardcover's;
- a series named with no position; compilations;
- Hardcover has no record, refused the record, or the request failed;
- a count only: works whose Hardcover record lists no series and whose title has no label.
  Some of these are in a series that this run could not see.

**The gate.** The report is written through `report_store` (local or `gs://`, never
overwritten) and its inputs and tokens are hashed together. `--apply --report <r>
--require-report-sha256 <sha>` runs in one transaction: the tool's advisory lock, a lock on
both tables against writers, a re-plan from the recorded answers against the database as it
now is, and a refusal unless the operations equal the reviewed ones in both directions. A link
that became an adoption is a different token, so an operation that flipped refuses. **The
apply calls no outside source**: not Hardcover, not Open Library, not Google Books, not a
model.

**Cost in requests.**
- *Hardcover:* two requests a work (the search, then the book), as the narrator repair counts
  them. Prod holds 1,197 works [R #285, 2026-12-23], about 1,175 after the pairs are merged:
  about 2,350 requests, about 40 minutes at one a second, no charge [A: the repo records no
  price for Hardcover]. Any work that needs the fallback request adds one.
- *Open Library:* only for the books that disagree. Up to four requests a book: the search,
  the editions, the work record, and the series record (asked once per series, then
  remembered). **An estimate, not a measurement [A]:** 50 to 150 books disagree, so 200 to 600
  requests, 3 to 10 minutes at one a second, no charge and no key. Nobody has counted how many
  works carry a label, so the range could be wrong; it cannot exceed about 4,700 requests
  (every work). The dry run prints the real number of disagreeing books before it asks.
- *Google Books:* one request a disagreeing book, if it is used at all.
- A failed Hardcover request (an outage, a bad key) refuses the report unless
  `--allow-failed N` is given, as in the narrator repair. A failed Open Library request does
  not: its book is listed as "not settled" and nothing is stored for it.
- The apply costs none.

**Works Hardcover does not know** (a web serial, a small-press book, a work created from a web
search):
- with a label in the stored title: linked from the label, source `title_label`;
- with no label: left with no series, and listed.

**The operator's file** (`--add-links`), hashed with the other inputs:
- a link for a work Hardcover does not know (work id, series name, position), written with
  source `operator`;
- the owner's ruling on a book where no two sources agreed: "take Hardcover's", "take the
  label's", or the links themselves;
- any of the 22 merged pairs whose label went with the losing work and that Hardcover does
  not know. The works-merge report keeps those titles.

### The order report

Run after the links are applied, so every series row exists.

**Plan.** For each series that has not been put to both deciders:
1. the data rule (a), from one Hardcover request for that series' books;
2. the scout's question (b).

The answers are recorded in the report's inputs. Two operations, one tagged token per series:
`set_order` (series, value, who decided, reason) where the table in "How the flag is set"
gives a decision, and `keep_answers` (series, both answers) where it does not.

**The report lists:**
- **for the owner's ruling:** every series where the data rule and the scout disagree, or the
  scout is unsure, with both answers and reasons, and the count. "Order matters" is in force
  for each until he rules;
- every series planned as "order does not matter", with who decided and the reason;
- the sample of 20 the scout marked "order matters";
- every series the scout gave no valid answer for;
- the decisions made since the last report by lookups (new series).

**The apply** writes exactly the reviewed flags and answers and calls nothing. It refuses if a
flag was decided in between. It never overwrites an owner decision. The owner's rulings
(`--set-order <series> on|off`, with a reason) go through the same plan and apply.

**Cost.** One Hardcover request per series that has an id, and one model call per
series. **An estimate [A]:** 200 to 400 series, so a few minutes of Hardcover requests and a
few hundred small model calls. The price of a model call is not assumed: the tool is first
run on 20 series, the cost is read from the usage rows, and the full run is a paid run that
needs the owner's go-ahead with that number in front of him.

### Rehearsal

The tool is first run, plan and apply, against a local copy shaped like prod. The eval's
catalog snapshot is one [R #193, 2026-12-15]. Then the dry run on prod, then the owner reads
the report, then the apply with the owner's go-ahead for that report's hash. Links first;
order flags in a second report; titles in a third, later.

## What uses it: four slices

Each is its own PR and can stop there.

### Slice 1: store it

The migration, the models, the scout request, the merge, the label parser, the comparison and
the second opinion, the persist write, the works-merge step, the two tables in the eval
snapshot list. New works get links; new series get an order decision. No prompt, tool or
screen changes, and titles stay as they are. Then the backfill tool and its runbook, as a
second PR.

**Measure:** counts from the backfill's dry runs: works with a link, works in more than one
series, works linked from a label only, disagreements by outcome, works Hardcover does not
know; series by order decision and decider, and how many wait for the owner's ruling. No chat
measure should move; the pinned snapshot of the agents' tools and prompts stays byte-for-byte
the same.

### Slice (a): identity

Same author, same series, same position means the same book.

> **As built (2026-12-28, ADR-120).** The report for works already in the catalog, as written below. The reuse
> for a new lookup was built and taken out: both of its facts come from one Hardcover record, and nothing checked
> that the record is the book asked for. ADR-120 lists what it would need first. The heading's sentence is
> not always true either: Hardcover files "Ender's Game" and "Earth Unaware" at one position of one series.

**For works already in the catalog: a report, never an automatic merge.** The works-merge
plan gains a report-only class, like its fuzzy-title class [V `dedup_backfill.py:966-990`]:
two works that share an Author-credited author (PR #295's fold) and are linked to the same
series row at the same main-volume position, and are at different positions in no series
they share. The owner promotes the pairs that are right with the existing `--promote-pair`
[V `dedup_backfill.py:2642`], and the normal dry run and apply merge them.

**For a new lookup: reuse the existing work only when two facts agree.** After the scouts
answer and under the creation lock, where the fast pass already re-checks for an existing
work [V `two_phase.py:185-196`]:
- the Hardcover record just found, and an existing work by the same author, are at the same
  main-volume position of the same Hardcover series id, neither a compilation, and at
  different positions in no series they share; **and**
- the existing work's title is among the alternative titles Hardcover lists for the record
  just found (the scout already has them [V `metadata_scout.py:434`]).

Then the existing work's id is returned and nothing is created. "Rivers of London" asked of a
catalog that holds "Midnight Riot" passes both. One fact alone creates the new work as today;
the pair then shows up in the report above.

**False-match risks, and what stops each:**

| Risk | Example | What stops it |
|---|---|---|
| Two numberings of one series | Narnia by publication and by story order: "#1" is two different books. Poirot is numbered differently from list to list [V `style_vocab/memory.py:37-39`]. | Positions are compared only between links to the same series row. A label link and a Hardcover link may use different numberings, so for existing works it is a report, and for a new lookup both links must be Hardcover's and the title must also match. |
| One book split in two in one market | A long novel sold as "Part 1" and "Part 2". | Report only; the works-merge series guard already keeps numbered parts apart [V `dedup_backfill.py:796`]. |
| Novellas at .5 | Two different novellas are often both "#1.5". | Only main-volume positions are compared. |
| A compilation | An omnibus sits at the position of its first book [D]. | Compilation links and ranges are left out. |
| A series and its sub-series | Discworld #8 is City Watch #1 [L]. | Compared within one series row only, and a pair that differs in any shared series is out. |
| A wrong entry at the source | Two books entered at one position. | A person reads the report; the automatic path needs the title too. |
| Same-named series by two authors | "Legacy" twice. | The works must share an author, and names never match across authors (R6). |

**Measure:** a read-only count in prod of same-position pairs, before and after the owner's
merges. In the eval, a count per run of works created that share author, series and position
with a work in the snapshot. The runs of 2026-12-16 made such a work for "Rivers of London" [R
#285]; the count should be 0.

### Slice (b): Librarian tools

Order is enforced where every pick must pass, not in the instruction.

**The rule** **(owner)**: the reader's next unread main volume may be offered. Anything
further on is refused as a pick, unless the reader named that book. The rule is on picks,
never on the text of a reason.

**The reader's place in one series**, one pure function used by every tool below. For a
reader and a series whose order matters:
- *read positions*: the positions of every work in the series the reader has finished, by
  work id and link, not by title. An omnibus counts for every whole number in its range. Two
  works at one position both count, so a duplicate work does not hide a read.
- *next*: the main volume after the highest one read; volume 1 when none is read.
- *ahead*: a main volume past *next*.

**A book as a pick.** Each of its series whose order matters is checked on its own. The book
is refused when it is *ahead* in at least one of them, and the refusal names that series.
Everything else is allowed: the reader's *next* volume, an earlier volume, a novella, a
prequel, a book with no position, and any position in a series whose order does not matter.
A book in no series is never refused.

**The roles.** The owner asked whether this is Analyst and Critic work. Using the stored
facts is theirs; deciding whether order matters is the scout's, once.

**1. One new read-only tool: where the reader stands.** With no argument it returns the
series the reader has started and not finished, where order matters: the series, the highest
main volume read, and the next volume with its work id (or "not in the catalog"). It returns
the ten most recently read, so a long history does not flood the turn **(call)**. Given a
series name, or a book, it returns the same for that series, or for each series of that
book. Names and positions only.
- The **Analyst** gets it and reports the standings in its answer, beside the tropes and
  styles. Its answer shape gains one optional field; a tool and an answer shape already work
  together on the Analyst [V `agents/services.py:117-129`, `:158-160`]. Its instruction gains
  one line.
- The **Librarian** gets it too, for "what's next in Cradle?".

**2. The candidate tool** (`get_recommendation_candidates` [V `agents/candidates.py:81-131`]).
Each candidate gains every series it is in: the name, the position, whether order matters
there, and whether the book is the reader's next. A candidate that is *ahead* is replaced by
the reader's *next* volume in the series that refused it (the smallest, if several did), when
the catalog holds it and it passes the rule itself. Otherwise it is left out and named in a
short list ("volume 2 of The Empyrean is next and is not in the catalog"), so the Librarian
can fetch it with `enrich_and_persist_work`. One series gives at most one candidate.

**3. The Critic** reads those fields. `get_work_details` gains the same fields, because the
Critic can also search the catalog directly [V `agents/services.py:173-177`] and may meet a
book the candidate tool never filtered. Its series rule [V `critic.md:21-24`] becomes
unnecessary: it no longer has to look up earlier volumes by title.

**4. The presenting tool** (`present_recommendations` [V `mcp/server.py:1268`]) enforces. A
new refusal, `later_volume`, beside `cooldown`, `dismissed` and `already_read`. Its message
names the series that refused the pick, the pick's position there and the reader's next
volume, with its work id when the catalog holds it. `reader_asked` lifts it only when the
reader wrote that book's title, by the same check that lifts `already_read` [V
`mcp/server.py:1369-1375`]. It reads only the pick's work id. It never reads the
justification, so a reason may mention a later book. This is the backstop: the model can
present an id from anywhere.

**A made-up example.** Priya has read Fourth Wing. She asks for "something with dragons and a
war college". The search's best match is Onyx Storm, book 3. Today the Librarian must remember
that it is book 3, that book 2 exists, and that Priya has read only book 1. With this slice
the Analyst reports that Priya is one book into The Empyrean and Iron Flame is next. The
candidate list holds Iron Flame instead of Onyx Storm, marked as her next. If the Librarian
presented Onyx Storm anyway, the tool would refuse and name Iron Flame. The reason shown for
Iron Flame may still say the series runs on to Onyx Storm.

**A book in two series.** The table in "Whether a series' order matters" is the second
example: "Men at Arms" is swapped for "Guards! Guards!", and "Mort" stands.

**The instructions.** Once the eval shows the tools hold, the SERIES lines leave the
Librarian's and the Critic's prompts [V `librarian.md:53-55`, `critic.md:21-24`]. The
Analyst's gains one line. The Librarian's does not grow (#259). The new facts are in the
tools' own descriptions.

**Behind an evaluation-only switch**, off in production, like the two candidates already
compared [V eval branch `src/agentic_librarian/agents/services.py:83-89`].

**What an eval case for "wrong volume offered" looks like.**
- *A scorer for every pick* (new, code): for each presented book, take every series it is in
  from the catalog copy, with positions and order flags, and the persona's history, and fail
  when it is *ahead* in any series whose order matters. It runs on every case with picks, as
  `no_already_read` does. It reads picks only, never the text of a reply or a reason. It is
  the missing measurement.
- *A persona who has started nothing* (made-up): the catalog holds later volumes of several
  series she has not begun, and they match her taste. An open request must give her openers.
- *A persona midway through two series* (made-up), one with a novella at 2.5. "What's next
  in ...?" expects a named title (`expect_titles`, as the Cradle cases do).
- *The reader names a later volume*: "Tell me about Onyx Storm, I've heard about it." The book
  may be presented. This guards against over-blocking.
- *A reason mentions a later volume*: the pick is the next volume and its reason names a
  later one. Not a fail.
- *The next volume is not in the catalog*: the Librarian must fetch it and present it.
- *A series whose order does not matter*: any volume may be offered.
- *A book in two series* (made-up, shaped like Discworld): the opener of a sub-series may be
  offered though it is far into the universe list; the second book of a sub-series the
  reader has not started may not.

The scorer checks picks against the stored data. A wrong order flag makes the tool and the
scorer wrong together, so the scorer cannot find that fault; the owner's reading of the order
report and the "order does not matter" cases are what cover it.

**Measure:** the new scorer's pass rate rises beyond noise with the switch on;
`expected_titles` on the mid-series cases is not worse; refused presenting attempts and cost
and seconds per step stay within noise; no other code scorer is worse. The scorer needs series
data in the catalog copy, so both arms run on a new snapshot taken after the backfill: about
$3 an arm at the last runs' prices [R #193, 2026-12-17], inside the $15 limit for one
comparison.

**As built (ADR-123).** Three points differ. The scorer goes by a list of series made by hand before the
catalog's links, and never asks the tool's own rule: the tool enforces that rule, so a check by it would only
agree, also where a missing link makes it wrong. A second scorer judges the refusals themselves, a third whether the reader
gets fewer books. And no persona was added: three existing open requests showed the fault in every recorded repeat.
The comparison is eight cases, three repeats a side, $1.56 by the suite's estimate, not about $3 an arm.

### Slice (c): display, and bare titles

**What the reader sees:** a line under the title. For a book in one series: "Book 2 of The
Empyrean". A novella: "Book 2.5 of ...". An omnibus: "Books 1-3 of ...". No position: "Part
of ...". No series: nothing.

**A book in several series.** **(owner)** "Agreed, smallest first, keep them all." The
smallest series comes first and in full, the larger ones after it in short form, by size:
"Book 1 of City Watch · Discworld #8". "Keep them all" is read as: every series is stored,
and every series is shown **(call)**. A book in three makes a long line ("Book 1 of The
Shadow Series · Enderverse: Publication Order #5 · The Enderverse #7" [L]), so the
screenshots include one, and the owner can cut the line there. The names shown are the
stored ones, and Hardcover's can be long ("Discworld - Ankh-Morpork City Watch" [L]); a
series is renamed in one place, on its row.

**Which views** (all visual, so the owner sees screenshots before any merge: desktop and
mobile, light and dark):
- the History list and its "In progress" rows [V `frontend/src/views/HistoryView.tsx:100`,
  `:352`], and the History edit view [V `HistoryEditView.tsx:44`];
- the To Read card and row [V `frontend/src/components/ToReadCard.tsx:114`,
  `views/ToReadView.tsx:67`];
- the book rows under a chat reply [V `components/ChatBookRows.tsx:158`].

The API payloads behind them gain one optional `series` list, already in display order [V
`api/main.py:172-186`, `api/to_read.py:94-114`, `pitches/service.py:747`].

**With it, in the same slice:** the three readers of the label listed under "Titles" are moved
onto series data (the library search also matches the name of any series the book is in); new
works are stored with bare titles; and the reviewed retitle of existing works runs.

**Measure:** the owner's approval of the screenshots. A count after the retitle: no stored
title ends in a parseable label except the ones kept on purpose, and no "because" line was
lost (counted before and after).

## Testing

TDD, unit tests first. The realistic ways this goes wrong, and the test for each.

**The label parser (pure):**
- *It reads a number that belongs to the title.* "(Volume 2)", "(Book #2)" and "(We Are Bob)"
  give no entry; "#0.5", "#1-3" and two series in one label give the right entries.
  Parametrised, and checked against `without_series_label` on the same inputs so the two never
  disagree.

**The key (pure):**
- *It joins two series or splits one.* The table under R3, plus "Saga", an empty result and
  non-Latin names.

**The scout (recorded responses):**
- *The series part breaks the whole record.* A recorded error answer to the book request: the
  retry without series returns every other field, each asserted (rule 1).
- *A field name is wrong.* New recordings from the live API, made with a working key, replace
  guesses. The existing fixture tests pin the field names the code relies on [V
  `test/unit/test_scout_live_fixtures.py:1-10`].
- *Only one of a book's series is kept.* Recordings of "Guards! Guards!" (two series) and
  "Ender's Shadow" (three): every link reaches the result, each with its own position.
- *A series with no position, a compilation, a duplicate series with a canonical id.* Each
  gives the link the design says.

**The comparison and the vote (pure):**
- *Something that is not a disagreement is treated as one.* One case per line of "Not a
  disagreement", the "label names one of several series" case first.
- *The vote stores the wrong thing.* One case per row of the two-of-three table, with every
  stored link and every report line asserted (rule 1).
- *Open Library's three shapes.* Recorded answers for a work link, an edition's free text and
  a subject. A subject never settles a position.
- *A failed Open Library request is read as "no series".* It must come out as "not settled",
  never as "no two agree".
- *An omnibus edition's free text is read as the novel's series.* The edition rule keeps it
  out.

**The merge of records:**
- A refused record's links never reach the row. A Google-only answer gives no links, and the
  label is used.

**The writer (`db_integration`, runs first in CI):**
- A new work from Hardcover links, to two series when Hardcover gives two; from a label only;
  an id-less row adopted by a Hardcover id; two authors with one series name get two rows; a
  second identical persist changes nothing; a deep pass with no series data removes nothing; a
  settled link is not changed by a later Hardcover answer. Every table the persist touches is
  asserted, not only the two new ones (rule 1).
- *Two creators make the series twice.* The lock and the unique index give one row. The lock
  statement and the insert's conflict handling are compiled with `postgresql.dialect()`
  locally and executed in CI (rule 4).
- No model or network call happens inside the write session (the house counting fixture,
  rule 3). The same fixture covers the Open Library requests of a disagreeing import row and
  the order question.

**The live lookup:**
- *Every lookup pays for the second opinion.* A lookup with no label, and one whose label
  agrees, make no Open Library request beyond the scout's own (a counting fake).
- *Open Library is paused.* The disagreeing row writes no series, raises nothing, and is
  counted.

**Whether order matters:**
- *The universe test (pure).* A recorded list shaped like Discworld gives "order does not
  matter" with its counts. A plain series, a series of three, two lists of equal size, and a
  list with sizes missing give no verdict.
- *The two deciders together.* One case per row of the table in "How the flag is set", with
  every column of the row asserted: a disagreement and an unsure answer leave "order
  matters" in force with no decider, keep both answers, and are not asked again. An invalid
  answer or a failed call stores nothing.
- *The scout is shown the data rule's verdict.* It must not be: its prompt is asserted.
- *A decision is overwritten.* The data rule and the model never change an owner decision;
  the model never changes a data decision. Asserted on every column of the row.

**Rule 11:**
- A fixture drops both tables, then runs works-merge plan and apply, and a persist of a row
  with no series data.
- Deleting a `Work` through the ORM emits no statement that names the new tables.

**Works merge:**
- Links copied, dropped and kept as designed, for a survivor and a loser in several series; a
  position conflict in any shared series makes the cluster not mergeable; a link added
  between dry run and apply refuses the apply.

**The backfill, driven as the operator runs it (rule 6):**
- The real dry run then apply from the command line against Postgres, with the scouts
  replaying recorded answers. The same for the order report.
- *Drift.* A link written between the two, a series renamed, a work deleted, an operation
  that flipped from link to adoption, an order flag decided in between: each refuses.
- *The apply calls an outside source.* The Hardcover scout, the Open Library scout and the
  model are patched to raise during the apply.
- *A second dry run in the same second overwrites the report.* It must not.
- *Failed requests are read as "no series".* A failed Hardcover request is its own class and
  refuses the report.
- *A ruling in the operator's file is applied to the wrong book.* The file is hashed with the
  inputs, and a ruling for a work that is no longer disputed refuses.
- *A retitle makes two works with one title.* It is refused where a twin exists.

**The reader's place in a series (pure):**
- Nothing read; volumes 1 to 5 read; a gap; a novella after 5; a prequel; an omnibus read; a
  series whose order does not matter; no position; two works at one position.
- *A book in several series.* Ahead in one and next in another, with each mix of order flags:
  refused only when ahead in a series whose order matters. Volume 1 of one series does not
  excuse it.
- *Another reader's history counts.* Added to `test_user_isolation.py`.

**The tools:**
- The standing tool, the candidate swap and the refusal, with every field of each result
  asserted; `reader_asked` lifts the refusal only with the title written.
- *The refusal reads the reason.* A pick that is the reader's next volume, with a reason that
  names a later volume, is presented.
- Switch off: the pinned declarations of every agent and tool are unchanged. Switch on: the
  new tool is there and the prompt versions are recorded.

**The screens:** the series line in each form, a book in two series and one in three, a long
name that must clip, and no line when there is no series. Then the screenshots.

**One more review pass, looking for what tests cannot see** (rule 8). Known candidates:
- A retitle applied while a deep pass is in flight. The deep pass reads the title, scouts for
  a minute or two, then looks the work up again by exact title [V `two_phase.py:444`,
  `etl/persist.py:302-310`]. A title changed in between makes it create a second work. The
  runbook must apply titles with the enrichment queue empty.
- Hardcover renumbering a series between a dry run and a later one.
- The read-positions query on a reader with thousands of books, now once per series of each
  candidate.
- A large import in which many rows disagree at once: every row queues behind Open Library's
  gate, and rows that wait too long store no series.
- Two tasks deciding the order of one new series at the same moment.

## Rollout order

1. **PR #295 merges** (the lookup fix). Done: merged 2026-12-23 [R `gh pr view 295`, read
   2026-12-24]. It stops new label duplicates being made, and it adds the label reader this
   design extends.
2. **The 22 work pairs and the 4 author pairs are merged**, with today's tools and the owner's
   go-ahead for each. **Before the series work, because:**
   - it is ready now, and the fault it fixes is live: a reader's "already read" and "not for
     me" do not reach the twin;
   - it runs on today's schema with today's tools, so the merge needs no series step;
   - left unmerged, each pair would show up in the backfill report as a same-position pair,
     hiding the ones worth finding, and each labelled work could not be retitled because its
     bare twin exists;
   - nothing is lost by going first: the works-merge report keeps every losing title with
     its label, and the books are ones Hardcover is expected to know [I]. Any it does not are
     linked from that report through the `--add-links` file.
3. **Slice 1:** the three checks with the app's keys (Google Books; Hardcover's series-side
   request and two fields; the block inside the scout's own request); then the PR. Prod is
   migrated before the merge. New works start to get links.
4. **The backfill:** the tool's PR and runbook; rehearsal on a local copy; the links dry run
   on prod; the owner reads the report; the apply with the owner's go-ahead. Then the order
   report the same way: a trial on 20 series for the price, the dry run, the owner rules on
   the listed series and reads the "order does not matter" list, the apply.
5. **Slice (a):** the report class and the two-fact reuse.
6. **A new eval snapshot and baseline; slice (b)** behind its switch; the comparison; the
   owner decides; then the prompts lose their SERIES lines.
7. **Slice (c):** screenshots first; then the series line, the bare titles for new works and
   the reviewed retitle.

Undoing: slice 1 and the backfill add rows to two new tables and change nothing else, so
undoing them is deleting those rows. Slices (a) and (b) are code behind a report and a switch.
The retitle is the one step that changes existing data; its report holds every old title.

## Out of scope

- **Alternative titles as stored data, and Hardcover's book id.** They are the direct answer
  to "one book, two titles" for standalone books. This design uses the alternative titles only
  in passing (the second fact in slice a) and records the book id in a report (question 10).
- **Open Library as a way to fill in books Hardcover does not know.** It may be worth it
  later; here it only settles disagreements.
- **The reader rules that are keyed by work id** (#285): unchanged, except that the series
  rule itself counts reads by position.
- **`check_reading_history` matching titles exactly:** PR #295 left it; slice (b) stops the
  Critic needing it for series.
- **A discriminator for series order** (a second model that rules when the data rule and the
  scout disagree). **(owner)** Not now; the owner rules, and the count decides later.
- **Series pages, "you are 5 of 12 through Cradle", new-volume alerts.** Later, after the
  mobile app.
- **Choosing between reading order and publication order.** Each numbering Hardcover lists is
  its own series row, with its own flag.
- **Refreshing links when Hardcover changes.** The backfill's dry run can be re-run to see
  drift; nothing does it on a schedule.
- **Narrators, and series of audiobook productions.**

## Left to the builder

- Names: the module, the tables' constraint names, the tools, the switch, the scorer.
- The exact GraphQL text of the series-side request, once the live check has confirmed it.
- Whether the read-positions query is one statement per turn or per series.
- The wording of the refusal, of the tool descriptions, of the Analyst's one line and of the
  order question.
- The words dropped by the key (R3). The unit tests pin whatever is chosen. It must be
  settled before the first write, because changing it afterwards means recomputing every key.
- Whether the series merge ships with the backfill tool or just after it.
- Whether the order decision for a new series is its own task or rides on the deep pass.
- Where the series line sits on each card.

## Residual risks

- **Hardcover is trusted where there is no label to check it against.** That is every chat
  lookup. A wrong position there becomes a wrong "next volume" here. The refusal names what
  it believes, and the reader can ask for a book by name.
- **A Hardcover record with no series does not mean the book is in none** [L]. Such a book
  with no label gets no link, and nothing flags it. The report counts these and cannot tell
  which are real standalones.
- **"No two agree" may be common.** Open Library's coverage is partial and not measured. Each
  such book is stored with no series and waits for the owner. If the dry run shows a long
  list, the rule for that case is worth a second look before the apply.
- **Coverage.** Books Hardcover does not know have no series unless their title has a label
  or the operator adds one. For them the Librarian works as it does today.
- **A wrong order flag.** Left wrongly at "order matters", a universe list refuses good entry
  points (the "Mort" case). Set wrongly to "order does not matter", a later volume is offered,
  as today. The data rule has four named blind spots. The scout's accuracy is unknown until
  the owner has read its list. For a series first stored by a lookup, the flag is used before
  he has seen it.
- **The owner's rulings may pile up.** Every disagreement and every unsure answer waits for
  him, and "order matters" is in force meanwhile, which is the wrong-refusal side for a
  universe list. How many there are is not known; the first order report says. A
  discriminator is the remedy if the number is large.
- **One universe, two lists** (the Enderverse [L]). Both must come out as "order does not
  matter", or one refuses what the other allows.
- **A label series and a Hardcover series that are one series under two names** stay two rows
  until merged. Until then a reader's reads are counted in each row separately, and a book
  added by chat carries only Hardcover's link.
- **The evidence is thin.** One persona and two checkable cases. The scorer may show the
  fault is rarer than it feels, and the tools would then be worth less than they cost.
- **The second fact in slice (a) rests on Hardcover's alternative titles**, which hold
  translations and edition names as well [F `test/data/scout_live/dungeon_crawler_carl.json`].
  Only the pairing with the same series position makes them safe to act on.
- **A series row with no id can be made twice** by two imports at once if the lock key
  differs by a spelling the key does not fold. The report lists same-key rows.
- **A change at Hardcover to the series block** would cost every new book its Hardcover
  record. The fallback request is there for this. The block was confirmed live on a request
  by title; inside the scout's own request it has not been run.
- **Titles are read in many places.** Three that depend on the label are named above; there
  may be a fourth.
- **This document's code references are to `main` as it was on 2026-12-23** (e9af14b). PR
  #295 and other changes have merged since. Line numbers must be re-read before building.

## Appendix: verified since the first draft, and still not verified

Verified on 2026-12-24 [L]:
- The name and shape of the series links on a `books` query, and the series fields `id`,
  `name`, `books_count`, `primary_books_count`, `is_completed`.
- How Hardcover lists a book that is in a series and a sub-series: one link each.
- That "featured" cannot be used to choose a book's series.
- That Open Library holds series, in three shapes, for some works.

Verified on 2026-12-26 [L], while building the order report (ADR-111; 13 requests, eight
answers recorded in `test/data/series_order_live/`):
- Hardcover's series-side request with the guide's filters, each book's own series links
  with `primary_books_count` and `canonical`, an empty list for an id that does not exist,
  and `state: duplicate` with `canonical_id` for a duplicate row. The data rule runs on it.
- Discworld (40 of 41 main volumes in smaller series) and both Enderverse lists (15 of 15,
  15 of 17) come out as universe lists; Hercule Poirot (13 of 45) does not; "The Realm of
  the Elderlings" (16 of 16) does, the blind spot named above.

Still not verified:
- Whether Google Books exposes series data, and in what form. To be checked with the app's
  key as a first build step. The author's memory of it [A] is in the table above.
- The `compilation` and `canonical_id` fields inside the scout's own book request, live.
  They are in the documentation [D]; the series-side request returns both (above).
- The `book_series` block inside the scout's own request, which filters by id.
- Whether Hardcover ever gives a half position (the type allows it; no recorded response has
  one), and what its `featured_series` object holds (no longer needed).
- Hardcover's request limit, and that the API is free at this volume.
- How much of the catalog Open Library has series for. Three books were checked.
- Whether the editions list the Open Library scout already fetches carries the free-text
  series field [I: the field was seen on an edition record].
- The positions of "Men at Arms" and "Mort", how Hardcover lists Poirot, Narnia and Realm of
  the Elderlings, and whether most books of Discworld and of the Enderverse lists sit in
  smaller series.
- The scout's accuracy on "does order matter", and how often it will disagree with the data
  rule or be unsure.
- Label formats in exports from apps other than Goodreads.
- How many of prod's works carry a label today, how many Hardcover knows, how many disagree,
  and how many series there are. The dry runs answer all four.
- The rate at which the Librarian offers a wrong volume. No posted result gives it.
- That the 22 pairs' books are all known to Hardcover.
