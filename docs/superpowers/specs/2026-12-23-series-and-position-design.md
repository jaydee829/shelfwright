# Storing a book's series and its position (GH #300)

Design. Status: draft for owner approval (2026-12-23). Nothing is built, and nothing here changes
the app or its data. Items marked **(owner)** were said by the owner on issue #300 or #285 and
are not reopened. Items marked **(call)** are the author's choices; correct any of them.

Evidence markers:
- **[V `path:line`]** read in the code at that place on `origin/main` (e9af14b), or on a named
  branch: `fix/285-catalog-match` (1ee07b9, PR #295, open) or `feat/193-eval-part2` (8f41b7d,
  draft PR #290).
- **[D]** read on 2026-12-23 in Hardcover's API documentation, through Context7 (library
  `/hardcoverapp/hardcover-docs`).
- **[F `file`]** read in a recorded API response kept in this repo.
- **[R]** read in a posted result or note (an issue comment, an ADR, the bug log), named there.
- **[A]** assumed or remembered, not checked. **[I]** the author's inference.

Nothing was run for this document: no test, no model call, no Hardcover call (the local key is
not valid), no database query, no MLflow query.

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
- The **Librarian** is the chat agent the reader talks to. The **Critic** ranks candidates for
  it. The **Explorer** searches the web for books the catalog does not hold.
- **Folding** a name means reducing it to what identifies it: lower case, no accents, no
  punctuation.
- The **works-merge tool** joins two works that are the same book into one. **Plan, report,
  apply** is this repo's way of changing prod data: a dry run writes a report listing every
  row it would touch, the owner reads it, and the apply does exactly that list or refuses.
- The **eval suite** runs scripted conversations with made-up readers (**personas**) and scores
  them (#193). A **code scorer** is a check done by code on what happened in a run.

## Questions for the owner

1. **Which shape?**
   **Recommended: a `series` table and a link table** (`work_series`) that holds the position.
   It is the only option that handles a book in two series, lets one series be renamed or
   merged in one place, and adds no column to `works` (so no existing tool or query changes).
   See "The data model".

2. **Is Hardcover's own series id the identity, with the name only for display?**
   **Recommended: yes.** Two links with the same Hardcover id are one series whatever the name
   says, which settles "The Empyrean" / "Empyrean" and "Rivers of London" / "Peter Grant"
   without comparing names. A series known only from a title label has no id. It is matched by
   its folded name, and only among series that already hold a book by the same author.

3. **When Hardcover and the title label disagree, which wins?**
   **Recommended: Hardcover.** The label is used only when Hardcover has no series for the book
   or does not know the book. Every disagreement is listed in the backfill report, not
   resolved silently.

4. **A book in several series: which one is shown and used for "next volume"?**
   **Recommended:** the one Hardcover marks as featured (for a label, the first one written).
   The others are stored and not shown in the first version.

5. **May "same author, same series, same position" ever join two works without a person
   looking?**
   **Recommended: no for works already in the catalog.** They are listed in the works-merge
   report and the owner promotes the pairs that are right. **For a new lookup, reuse the
   existing work only when two facts agree:** the same Hardcover series id and main-volume
   position, and the existing work's title is one of the alternative titles Hardcover lists for
   the book just found. One fact alone creates the new work, as today.

6. **How strict is "no later volume first"?**
   **Recommended:** the presenting tool refuses a pick that is more than one main volume past
   the highest main volume the reader has read in that series (past volume 1 if they have read
   none), unless the reader wrote that book's title in the conversation. Novellas and prequels
   never block and are never required. A book with no known position is never refused.

7. **Series where order does not matter (Discworld, Poirot): an off switch?**
   **Recommended: yes**, a flag on the series row, set by the operator, default "order
   matters". Without it the rule in question 6 would turn away good entry points.

8. **Do stored titles become bare ("Fourth Wing")?**
   **Recommended: yes, as the last step.** Today the label in the title is the only place a
   reader sees the series. Titles change only once the app shows "Book 1 of The Empyrean", and
   existing titles change through a reviewed list, not a script. The import's own record of
   what the reader uploaded keeps the title as written.

9. **The backfill asks Hardcover about every work: about 2,400 requests, 40 minutes, no
   charge. Go-ahead?**
   **Recommended:** approve the dry run once the tool has been reviewed (it reads prod and
   writes only a report). The apply is a separate approval, after the report has been read.
   It needs a working Hardcover key; the local one is not valid.

10. **Should the backfill keep Hardcover's own id for each book?**
    The dry run learns it for every work, and two works with the same Hardcover book id are the
    same book whatever their titles (the UK and US title problem, series or not).
    **Recommended:** record it in the report and list works that share one as duplicate
    candidates. Storing it in the database is a follow-up issue, not part of #300.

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
  PR #295 fixes the lookup by ignoring a trailing label (`without_series_label`) [V branch
  `fix/285-catalog-match`, `pitches/title_match.py:118-151`]. It does not store the series.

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

### What the Librarian is told

There is a rule, in three prompts, and no tool behind it.

- Librarian: "prefer the FIRST book of a series, or the user's NEXT unread volume if they are
  mid-series. Never a later entry they haven't reached." [V
  `agents/prompt_files/librarian.md:53-55`]. It is also told that a different volume is a
  different work id and must be fetched before it is presented [V `librarian.md:130-132`].
- Critic: recommend the first book unless the reader is mid-series; "then use
  'check_reading_history' on earlier volumes" [V `agents/prompt_files/critic.md:21-24`].
- Explorer: report the first book of a series instead of a later one [V
  `agents/prompt_files/explorer.md:18-19`].

What the tools give it:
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
| A link type `book_series` joins a book to a series: `book_id`, `series_id`, `position` (a decimal number), `details` ("text form of position"), `featured` ("the series is featured on the book"), `compilation`. | Hardcover | [D] |
| For a compilation, `position` is the first book it holds and `details` is the range: "1-3" with position 1. | Hardcover | [D]; [F `test/data/scout_live/dungeon_crawler_carl.json`: a "3 Books Collection Set" at position 1.0, `compilation` true] |
| A series has its own `id`, `name`, `slug`, a primary `author_id`, `books_count`, `primary_books_count` ("main series books (excluding companions)"), `is_completed`. | Hardcover | [D] |
| A duplicate series points at the real one: `canonical_id` ("canonical series if duplicate"), `state` ("active, duplicate"). | Hardcover | [D] |
| A search result carries `series_names` (a list), `featured_series_position` (a number) and `featured_series` ("object containing information about the series"). | Hardcover | [D]. The first two also [F, all eight files in `test/data/scout_live/`]. |
| In 53 recorded search results: 35 name a series, none names two, 2 name a series with no position, none has a half position. | Hardcover | [F `test/data/scout_live/`, recorded 2026-12-11] |
| Hardcover's own names vary: one response holds "The Bloodsworn Saga" (the boxed set) and "Bloodsworn Saga" (the first book). | Hardcover | [F `test/data/scout_live/the_shadow_of_the_gods.json`] |
| What is inside `featured_series`, and whether it holds the series id. | Hardcover | **Not verified.** The fixtures were trimmed to the fields the scouts read. |
| That a `books` query can ask for `book_series { ... series { id name } }` under that name. | Hardcover | **[A].** The docs show the link type with a `book` field and a `series` field, and a query from the series side. The book-side name was not on a page read. |
| How a book in a series and a sub-series is listed (two links, one featured). | Hardcover | **[A]**, from the `featured` flag's description. |
| The request limit. | Hardcover | **[A].** The narrator repair paces itself at one request a second, "60 a minute" [V `etl/narrator_repair.py:70-72`]. |
| Series data. | Google Books | None is read, and none is in the recorded responses: their `volumeInfo` keys are title, subtitle, authors, date, identifiers, page count, language, categories [F `test/data/scout_live/`]. The record guard says "Google Books gives no series data" [V `record_guard.py:48`]. Whether the API has a series field the scout does not ask for: **[A]**, not checked. |
| Series data. | Open Library | None is requested [V `open_library.py:90`] and none is in the recorded responses [F `test/data/open_library/`]. Whether its edition records carry a free-text series field: **[A]**, not checked. |
| A series label. | The reader's import | Present in the title cell of a Goodreads export [R #285: 22 pairs]. Other apps' exports: not checked. |

**What this means.** Hardcover is the only source with series as data, and it has what the
design needs: an id that survives a rename, a decimal position, a text position for ranges, a
flag for the main series and a flag for compilations. The search result is not enough on its
own: it gives names with no ids, and one position without saying which name it belongs to.
The book request must ask for the links.

**Before any code depends on it**, one request with a working key must confirm the book-side
field name and what `featured_series` holds. The repo has a script for live checks
(`scripts/scout_smoke.py`). This is the first build step.

## Goals

1. A work's series, position and main series are stored as data, from Hardcover first and
   from a title label second.
2. One series is one row, whatever its spellings, and can be renamed or merged in one place.
3. No existing table gains a column, and no existing operator tool has to change to keep
   working.
4. The Librarian's tools know the reader's next unread volume and refuse a later one. The
   instruction gets shorter (#259).
5. Two works at the same place in the same series by the same author are found and offered
   for merging.
6. The app can show "Book 2 of The Empyrean", and titles can then be bare.
7. Each slice ships and is measured on its own.

## Non-goals

- A series page, browsing by series, or sorting the library by series.
- Telling the reader a new volume is out.
- Series data from Google Books or Open Library.
- Storing Hardcover's book id or its alternative titles (question 10).
- Changing a stored title to the source's own title, or removing subtitles ("First Lie Wins: A
  Novel").
- The command-line Claude backend and the one-shot pipeline; this is about web chat.

## Anti-goals (a failure even if it works)

- Two works are joined, or one is returned in place of the other, on series position alone.
- A reader is refused a book they asked for by name.
- A reader who starts Discworld is told to read 40 books in order.
- A series name match joins two authors' different series.
- A title loses its label before the series is stored and visible, so the text is lost.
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
- No new dependency: this is two tables, a parser and comparisons.

## The data model

### Three options

**A. A `series` table and a `work_series` link table (recommended).** One row per series; one
row per book-in-series, holding the position.

**B. Two columns on `works`:** `series_name` and `series_position`. This is what the June
design proposed and deferred [R `2026-06-05-conversation-tuning-design.md:98-102`].

**C. One JSON column on `works`:** a list such as
`[{"name": "The Empyrean", "position": 2}]`.

| Question | A: tables | B: two columns | C: JSON column |
|---|---|---|---|
| A book in several series | One link row each; one marked main. | Not possible. | Possible. |
| Positions 0.5, and ranges (omnibus 1-3) | Decimal `position`, optional `position_end`, the source's text kept. | One decimal; a range does not fit. | Anything fits, and nothing is checked. |
| "The Empyrean" / "Empyrean" | One row; the name is display only. | The spelling is copied onto every book, so every book must be compared and fixed. | Same as B. |
| "Rivers of London" / "Peter Grant" | One row when both come from Hardcover (one id). Else two rows until merged once. | Two strings forever, unless every row is rewritten. | Same as B. |
| Renaming a series | Update one row. | Update every book's row. | Rewrite every book's JSON. |
| Merging two series | Re-point link rows, delete one row. | A bulk rename. | A bulk rewrite. |
| What works-merge must do | One new step (below). | Choose which of two differing values wins. | Merge two lists by hand-written rules. |
| "All books of a series, in order" | An indexed query. | A query on a text column. | A JSON query. |
| Existing tools (rule 11) | Nothing changes: no column is added to an existing table. | Every load of a work names the new columns. They must be deferred, as `metadata_source` is [V `db/models.py:109-119`], and each gate tool re-checked. | Same as B. |
| Size of the change | Two tables, two models, one writer module. | Smallest. | Small. |

**Why A.** The authors table shows what B and C cost. Authors are unique on the lower-cased
name only, so spelling variants became separate rows: 4 pairs today [R #285], 54 combined
credits earlier, and a repair tool of 1,149 lines with its own ADR to clean them (ADR-082) [V
`etl/author_credit_repair.py`]. B and C would put a series name on every book with no row to
repair. A also keeps `works` untouched, which is the cheapest way to obey rule 11. Its cost is
one more join, at 1,200 works.

### Sketch of A

```text
series
  id                   uuid, primary key
  name                 text, as shown to readers
  match_key            text, the folded name (see "The matching rule")
  alias_keys           text[], other folded names that mean this series
  hardcover_series_id  integer or null; unique when set
  order_matters        boolean, default true (question 7)
  created_at

work_series
  work_id        -> works.id
  series_id      -> series.id
  position       numeric(7,2) or null   1, 2, 0.5; null = in the series, place unknown
  position_end   numeric(7,2) or null   set for a volume that holds several: 1 and 3 for "1-3"
  position_text  text or null           as the source wrote it
  is_primary     boolean                at most one per work (a partial unique index)
  is_compilation boolean
  source         'hardcover' | 'title_label' | 'operator'
  created_at
  primary key (work_id, series_id); index on (series_id, position)
```

Notes:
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
  Hardcover's empty answer is recorded in the backfill report, not in the database.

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
- delete the loser.

**(call)** It is a class of the backfill tool, not a tool of its own. It should be about a
third the size of the narrator repair [I].

### What works-merge must do with series links

One new step in the merge of a cluster, between contributors and the deletion of the losing
works [V `etl/dedup_backfill.py:1747-1797`]:
- a loser's link to a series the survivor is not in: copied to the survivor;
- the same series at the same position: the loser's link is dropped;
- **the same series at different positions: the cluster is not merged.** Two works at
  positions 1 and 2 of one series are two books. The cluster is listed for the operator. This
  makes series data a safety check on every later works merge;
- the survivor keeps its main series; with none, it takes the loser's.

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

**R4. Adoption.** When a Hardcover series arrives, no row has its id, and R2 finds a row with
no id, that row takes the id and Hardcover's name. Its old key goes into `alias_keys`. So a
series first seen in a label and later met in Hardcover stays one row.

**R5. Otherwise a new row.** No edit distance, no "one name's words inside the other's", no
embeddings. The catalog was burned by loose matching before (#70), and ADR-082 refused
catalog-wide fuzzy matching of authors for the same reason.

**R6. Names never match across authors.** Two authors' series both called "Legacy" are two
rows. A series written by several authors has one Hardcover id, so R1 covers it.

**R7. Two names for one series** ("Rivers of London" / "Peter Grant") are one row when both
come from Hardcover (R1). When one comes from a label on a book Hardcover does not know, there
are two rows until the operator merges them once; the merge records the alias.

**R8. Concurrency.** Creating a series takes a transaction-scoped advisory lock on its key, as
creating a work does [V `two_phase.py:186-192`], and the unique index on the Hardcover id is
the backstop, recovered by re-reading as authors are [V `etl/persist.py:333-342`].

Why the id and not the name: authors had no source id to key on, and names were all there
was. Series have one. A name rule decides only the leftover cases, and inside one author's
books a wrong match is rare and easy to see.

Named limits:
- A book Hardcover does not know, with a label spelled unlike the catalog's row, makes a
  second row (R7). The backfill report lists such rows; the operator merges them.
- An author with a series and a sub-series whose names differ only by a dropped word
  ("Mistborn" and "The Mistborn Saga") get one row from labels. The positions then disagree
  for some books, and the report lists the disagreement.
- Hardcover's series data is trusted as given, as the record guard already trusts it [V
  `record_guard.py:51`].

## Where series is written

One new module is the only writer of the two tables, as `style_vocab/service.py` is for style
rows. Everything below goes through it.

1. **The Hardcover scout.** The book request [V `metadata_scout.py:507-578`] also asks for the
   book's series links: for each, the position, the text position, the featured and
   compilation flags, and the series' id, name and canonical series [D for the fields; A for
   the name of the link on a book]. It is the same request, so there is no extra call. If
   Hardcover answers that request with an error, it is sent once more without the series
   part, as the audiobook fields already are [V `metadata_scout.py:570-576`]. A change at
   Hardcover then costs the series data, not the whole record.
2. **The scout's result** gains one key, the list of links. The two search-result keys the
   record guard reads stay as they are.
3. **The merge of the scouts' records** [V `metadata_scout.py:882-1016`] takes the links from
   the first record the guard accepted that has the key. A refused record contributes nothing,
   as now [V `metadata_scout.py:913-925`].
4. **The title label.** A parser next to `without_series_label` returns each entry of a label
   as name, position and range. "(Discworld, #8; City Watch, #1)" gives two entries, the first
   one main. The fast pass adds the entries to the row it persists.
5. **Persist** [V `etl/persist.py:269`], once the work exists:
   - Hardcover gave links: they are written. The label is only compared; a different series
     key or position is logged and counted (question 3).
   - Hardcover gave none, or does not know the book: the label's entries are written with
     source `title_label`.
   - Neither: nothing is written.
6. **A later pass never removes a link because it did not see one.** The deep pass has no
   Hardcover scout [V `orchestration/definitions.py:41-50`] and leaves links alone. A later
   Hardcover answer adds missing links and upgrades a label link to a Hardcover one (R4). It
   does not change the position on an existing Hardcover or operator link; the backfill's dry
   run reports such drift for a person to decide. An existing edition's date is protected the
   same way [V `persist.py:167-168`].
7. **A lookup that finds an existing work writes nothing**, as today [V
   `two_phase.py:151-154`]. Existing works get their links from the backfill.

### Titles

- **Until the display slice ships, nothing about titles changes.** The import keeps storing
  the label. #300 says why: before series is stored, removing the label loses the text.
- **With the display slice, a new work's title is stored bare** when its label was parsed and
  the stored links include that series. If the label named a series that was not stored (a
  disagreement), the title is kept as written. A title whose label means "not the whole of it"
  is also kept: "Saga (Saga, #2)", "Mistborn (Mistborn, #1-3)" [V branch
  `fix/285-catalog-match`, `title_match.py:118-151`].
- **Titles already stored** change through the backfill tool, as their own tagged operation
  in a reviewed report. A title is changed only when the work has the matching link and no
  other work by the same author already has the bare title. `import_rows.raw_title`, the
  reader's own upload, is never changed.
- **Three things read the label from a stored title today and must be fed from series data
  first**, or they get worse when titles become bare:
  1. the `reader_asked` check learns "this word before the colon is a series name" from the
     label [V `title_match.py:173-180`];
  2. the library search matches the title's text, so "Empyrean" finds the books only because
     the label is in the title [V `api/main.py:212-238`];
  3. the "because you loved X" line on a card looks X up among the reader's history titles by
     exact lower-cased text [V `pitches/service.py:417-424`]. A changed title makes the stored
     X stop matching, and the line disappears without an error. The merge of the 22 pairs has
     the same effect on any reason that names a losing title; that is worth a check before
     that merge.

## The backfill

An operator tool in the house style, modelled on the narrator repair, which already asks
Hardcover in a dry run and applies from the recorded answers [V
`etl/narrator_repair.py:33-41`, `:74-82`].

**Plan (dry run).** In a read-only transaction it reads every work's id, title and
Author-credited names, with explicit columns. It closes the transaction, then asks the
Hardcover scout about each work, paced at one request a second. The record guard must accept
each record. The answers are recorded in the report's inputs.

**How a work is classified: by structure only** (rule 7).
- Hardcover has a record the guard accepts, and it lists series links.
- Hardcover has a record and lists none.
- Hardcover has no record, or the guard refuses it.
- The stored title ends in a label the parser accepts (a property of the text).

No sometimes-filled column decides anything: not `metadata_source`, not `deep_enriched_at`,
not the description. The style scout's stored note also states a series, but it is a model's
text and exists for some works only. It is shown beside each planned link as a cross-check
("the note agrees" / "the note says otherwise") and never causes a write.

**Operations**, each a tagged token naming its rows by id:
- `create_series` (key, name, Hardcover id or none);
- `adopt_series` (an id-less row takes a Hardcover id);
- `link` (work, series, position, range, main flag, source);
- `merge_series` (only pairs the operator named, or two id-less rows with one key and a shared
  author);
- `retitle` (work, old title, new title), planned only with `--retitle`, in the display slice.

**Report-only lists**, for the owner's eye:
- works at the same main-volume position of the same series with a shared author (duplicate
  candidates; see the identity slice);
- works that resolve to one Hardcover book id (question 10);
- label and Hardcover disagree (name or position);
- a stored link's position differs from Hardcover's;
- a series named with no position; compilations;
- Hardcover has no record, refused the record, or the request failed.

**The gate.** The report is written through `report_store` (local or `gs://`, never
overwritten) and its inputs and tokens are hashed together. `--apply --report <r>
--require-report-sha256 <sha>` runs in one transaction: the tool's advisory lock, a lock on
both tables against writers, a re-plan from the recorded answers against the database as it
now is, and a refusal unless the operations equal the reviewed ones in both directions. A link
that became an adoption is a different token, so an operation that flipped refuses. **The
apply never calls Hardcover.**

**Cost in Hardcover calls.** Two requests a work (the search, then the book), as the narrator
repair counts them. Prod holds 1,197 works [R #285, 2026-12-23], about 1,175 after the pairs
are merged: about 2,350 requests, about 40 minutes at one a second, no charge [A: the repo
records no price for Hardcover]. Any work that needs the fallback request adds one. A failed
request (an outage, a bad key) refuses the report unless `--allow-failed N` is given, as in
the narrator repair. The apply costs none.

**Works Hardcover does not know** (a web serial, a small-press book, a work created from a web
search):
- with a label in the stored title: linked from the label, source `title_label`;
- with no label: left with no series, and listed. The operator may give links for them in an
  `--add-links` file (work id, series name, position), written with source `operator` and
  hashed with the other inputs. The same file covers any of the 22 merged pairs whose label
  went with the losing work and that Hardcover does not know. The works-merge report keeps
  those titles.

**Rehearsal.** The tool is first run, plan and apply, against a local copy shaped like prod.
The eval's catalog snapshot is one [R #193, 2026-12-15]. Then the dry run on prod, then the
owner reads the report, then the apply with the owner's go-ahead for that report's hash.
Links first; titles in a second report later.

## What uses it: four slices

Each is its own PR and can stop there.

### Slice 1: store it

The migration, the models, the scout request, the merge, the label parser, the persist write,
the works-merge step, the two tables in the eval snapshot list. New works get links. No
prompt, tool or screen changes, and titles stay as they are. Then the backfill tool and its
runbook, as a second PR.

**Measure:** counts from the backfill's dry run: works with a link, works linked from a label
only, disagreements, works Hardcover does not know. No chat measure should move; the pinned
snapshot of the agents' tools and prompts stays byte-for-byte the same.

### Slice (a): identity

Same author, same series, same position means the same book.

**For works already in the catalog: a report, never an automatic merge.** The works-merge
plan gains a report-only class, like its fuzzy-title class [V `dedup_backfill.py:966-990`]:
two works that share an Author-credited author (PR #295's fold) and are linked to the same
series row at the same main-volume position. The owner promotes the pairs that are right with
the existing `--promote-pair` [V `dedup_backfill.py:2642`], and the normal dry run and apply
merge them.

**For a new lookup: reuse the existing work only when two facts agree.** After the scouts
answer and under the creation lock, where the fast pass already re-checks for an existing
work [V `two_phase.py:185-196`]:
- the Hardcover record just found, and an existing work by the same author, are at the same
  main-volume position of the same Hardcover series id, neither a compilation; **and**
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
| A series and its sub-series | Discworld #8 is City Watch #1. | Compared within one series row only. |
| A wrong entry at the source | Two books entered at one position. | A person reads the report; the automatic path needs the title too. |
| Same-named series by two authors | "Legacy" twice. | The works must share an author, and names never match across authors (R6). |

**Measure:** a read-only count in prod of same-position pairs, before and after the owner's
merges. In the eval, a count per run of works created that share author, series and position
with a work in the snapshot. The runs of 2026-12-16 made such a work for "Rivers of London" [R
#285]; the count should be 0.

### Slice (b): Librarian tools

Order is enforced where every pick must pass, not in the instruction.

**The reader's place in a series**, one pure function used by all three tools below. For a
reader and a series whose order matters:
- *read positions*: the positions of every work in the series the reader has finished, by
  work id and link, not by title. An omnibus counts for every whole number in its range. Two
  works at one position both count, so a duplicate work does not hide a read.
- *next*: the main volume after the highest one read; volume 1 when none is read.
- *ahead*: a main volume past *next*. Everything else is allowed: an earlier volume, a
  novella, a prequel, a book with no position, any book of a series whose order does not
  matter, a book that is volume 1 of any series it is in.

**1. The candidate tool** (`get_recommendation_candidates` [V `agents/candidates.py:81-131`]).
Each candidate gains its main series, its position and whether it is the reader's next. A
candidate that is *ahead* is replaced by the reader's *next* volume when the catalog holds it,
and otherwise left out and named in a short list ("volume 2 of The Empyrean is next and is not
in the catalog"), so the Librarian can fetch it with `enrich_and_persist_work`. One series
gives at most one candidate.

**2. The presenting tool** (`present_recommendations` [V `mcp/server.py:1268`]). A new
refusal, `later_volume`, beside `cooldown`, `dismissed` and `already_read`. Its message names
the series, the pick's position and the reader's next volume, with its work id when the
catalog holds it. `reader_asked` lifts it only when the reader wrote that book's title, by the
same check that lifts `already_read` [V `mcp/server.py:1369-1375`]. This is the backstop: the
model can present an id from anywhere, and the Critic can search the catalog directly [V
`agents/services.py:173-177`].

**3. One new read-only tool**, for "what's next in Cradle?": given a series name, or a book in
it, it returns the series, what the reader has read of it, and the next volume with its work
id. Names and positions only.

**A made-up example.** Priya has read Fourth Wing. She asks for "something with dragons and a
war college". The search's best match is Onyx Storm, book 3. Today the Librarian must remember
that it is book 3, that book 2 exists, and that Priya has read only book 1. With this slice
the candidate list holds Iron Flame instead, marked as her next in The Empyrean. If the
Librarian presented Onyx Storm anyway, the tool would refuse and name Iron Flame.

**The instruction gets shorter (#259).** Once the eval shows the tools hold, the SERIES lines
leave the Librarian's and the Critic's prompts [V `librarian.md:53-55`, `critic.md:21-24`].
Nothing is added to either. The new facts are in the tools' own descriptions.

**Behind an evaluation-only switch**, off in production, like the two candidates already
compared [V eval branch `src/agentic_librarian/agents/services.py:83-89`].

**What an eval case for "wrong volume offered" looks like.**
- *A scorer for every pick* (new, code): for each presented book, take its main series and
  position from the catalog copy and the persona's history, and fail when it is *ahead*. It
  runs on every case with picks, as `no_already_read` does. It is the missing measurement.
- *A persona who has started nothing* (made-up): the catalog holds later volumes of several
  series she has not begun, and they match her taste. An open request must give her openers.
- *A persona midway through two series* (made-up), one with a novella at 2.5. "What's next
  in ...?" expects a named title (`expect_titles`, as the Cradle cases do).
- *The reader names a later volume*: "Tell me about Onyx Storm, I've heard about it." The book
  may be presented. This guards against over-blocking.
- *The next volume is not in the catalog*: the Librarian must fetch it and present it.
- *A series whose order does not matter*: any volume may be offered.

**Measure:** the new scorer's pass rate rises beyond noise with the switch on;
`expected_titles` on the mid-series cases is not worse; refused presenting attempts and cost
and seconds per step stay within noise; no other code scorer is worse. The scorer needs series
data in the catalog copy, so both arms run on a new snapshot taken after the backfill: about
$3 an arm at the last runs' prices [R #193, 2026-12-17], inside the $15 limit for one
comparison.

### Slice (c): display, and bare titles

**What the reader sees:** a line under the title, from the work's main series: "Book 2 of The
Empyrean". A novella: "Book 2.5 of ...". An omnibus: "Books 1-3 of ...". No position: "Part
of ...". No series: nothing.

**Which views** (all visual, so the owner sees screenshots before any merge: desktop and
mobile, light and dark):
- the History list and its "In progress" rows [V `frontend/src/views/HistoryView.tsx:100`,
  `:352`], and the History edit view [V `HistoryEditView.tsx:44`];
- the To Read card and row [V `frontend/src/components/ToReadCard.tsx:114`,
  `views/ToReadView.tsx:67`];
- the book rows under a chat reply [V `components/ChatBookRows.tsx:158`].

The API payloads behind them gain one optional `series` object [V `api/main.py:172-186`,
`api/to_read.py:94-114`, `pitches/service.py:747`].

**With it, in the same slice:** the three readers of the label listed under "Titles" are moved
onto series data (the library search also matches the series name); new works are stored with
bare titles; and the reviewed retitle of existing works runs.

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
- *A series with no position, a compilation, a duplicate series with a canonical id.* Each
  gives the link the design says.

**The merge of records:**
- A refused record's links never reach the row. A Google-only answer gives no links, and the
  label is used.

**The writer (`db_integration`, runs first in CI):**
- A new work from Hardcover links; from a label only; an id-less row adopted by a Hardcover
  id; two authors with one series name get two rows; a second identical persist changes
  nothing; a deep pass with no series data removes nothing. Every table the persist touches is
  asserted, not only the two new ones (rule 1).
- *Two creators make the series twice.* The lock and the unique index give one row. The lock
  statement and the insert's conflict handling are compiled with `postgresql.dialect()`
  locally and executed in CI (rule 4).
- No model or network call happens inside the write session (the house counting fixture,
  rule 3).

**Rule 11:**
- A fixture drops both tables, then runs works-merge plan and apply, and a persist of a row
  with no series data.
- Deleting a `Work` through the ORM emits no statement that names the new tables.

**Works merge:**
- Links copied, dropped and kept as designed; a position conflict makes the cluster not
  mergeable; a link added between dry run and apply refuses the apply.

**The backfill, driven as the operator runs it (rule 6):**
- The real dry run then apply from the command line against Postgres, with the scout
  replaying recorded answers.
- *Drift.* A link written between the two, a series renamed, a work deleted, an operation
  that flipped from link to adoption: each refuses.
- *The apply calls Hardcover.* The scout is patched to raise during the apply.
- *A second dry run in the same second overwrites the report.* It must not.
- *Failed requests are read as "no series".* A failed request is its own class and refuses
  the report.
- *A retitle makes two works with one title.* It is refused where a twin exists.

**The reader's place in a series (pure):**
- Nothing read; volumes 1 to 5 read; a gap; a novella after 5; a prequel; an omnibus read; a
  series whose order does not matter; no position; two works at one position.
- *Another reader's history counts.* Added to `test_user_isolation.py`.

**The tools:**
- The candidate swap and the refusal, with every field of both results asserted; `reader_asked`
  lifts the refusal only with the title written.
- Switch off: the pinned declarations of every agent and tool are unchanged. Switch on: the
  new tool is there and the prompt versions are recorded.

**The screens:** the series line in each form, a long name that must clip, and no line when
there is no series. Then the screenshots.

**One more review pass, looking for what tests cannot see** (rule 8). Known candidates:
- A retitle applied while a deep pass is in flight. The deep pass reads the title, scouts for
  a minute or two, then looks the work up again by exact title [V `two_phase.py:444`,
  `etl/persist.py:302-310`]. A title changed in between makes it create a second work. The
  runbook must apply titles with the enrichment queue empty.
- Hardcover renumbering a series between a dry run and a later one.
- The read-positions query on a reader with thousands of books.

## Rollout order

1. **PR #295 merges** (the lookup fix). It stops new label duplicates being made, and it adds
   the label reader this design extends.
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
3. **Slice 1:** one request with a working key to confirm Hardcover's field names; then the
   PR. Prod is migrated before the merge. New works start to get links.
4. **The backfill:** the tool's PR and runbook; rehearsal on a local copy; the dry run on
   prod; the owner reads the report; the apply (links only) with the owner's go-ahead.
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
- **The reader rules that are keyed by work id** (#285): unchanged, except that the series
  rule itself counts reads by position.
- **`check_reading_history` matching titles exactly:** PR #295 left it; slice (b) stops the
  Critic needing it for series.
- **Series pages, "you are 5 of 12 through Cradle", new-volume alerts.** Later, after the
  mobile app.
- **Reading order against publication order.** One numbering per series, the source's.
- **Refreshing links when Hardcover changes.** The backfill's dry run can be re-run to see
  drift; nothing does it on a schedule.
- **Narrators, and series of audiobook productions.**

## Left to the builder

- Names: the module, the tables' constraint names, the tool, the switch, the scorer.
- The exact GraphQL text, once the live check has confirmed the field names.
- Whether the read-positions query is one statement per turn or per series.
- The wording of the refusal and of the tool descriptions.
- The words dropped by the key (R3). The unit tests pin whatever is chosen. It must be
  settled before the first write, because changing it afterwards means recomputing every key.
- Whether the series merge ships with the backfill tool or just after it.
- Where the series line sits on each card.

## Residual risks

- **Hardcover is trusted.** A wrong position there becomes a wrong "next volume" here. The
  refusal names what it believes, and the reader can ask for a book by name.
- **Coverage.** Books Hardcover does not know have no series unless their title has a label
  or the operator adds one. For them the Librarian works as it does today.
- **The numbering of long, loose series** differs between sources. The order switch
  (question 7) is the remedy, and it starts empty: the first readers of such a series may
  meet the refusal before the flag is set.
- **The evidence is thin.** One persona and two checkable cases. The scorer may show the
  fault is rarer than it feels, and the tools would then be worth less than they cost.
- **The second fact in slice (a) rests on Hardcover's alternative titles**, which hold
  translations and edition names as well [F `test/data/scout_live/dungeon_crawler_carl.json`].
  Only the pairing with the same series position makes them safe to act on.
- **A series row with no id can be made twice** by two imports at once if the lock key
  differs by a spelling the key does not fold. The report lists same-key rows.
- **A wrong field name in the scout's request** would cost every new book its Hardcover
  record. The fallback request and the live check are there for this, and neither has been
  run.
- **Titles are read in many places.** Three that depend on the label are named above; there
  may be a fourth.

## Appendix: not verified

- What Hardcover's `featured_series` object holds, and whether a search result alone gives a
  series id.
- The name of the series link on a `books` query.
- How Hardcover lists a book that is in a series and a sub-series, and whether it ever gives a
  half position (the type allows it; no recorded response has one).
- Hardcover's request limit, and that the API is free at this volume.
- Whether Google Books or Open Library expose series fields the scouts do not ask for.
- Label formats in exports from apps other than Goodreads.
- How many of prod's works carry a label today, and how many Hardcover knows. The dry run
  answers both.
- The rate at which the Librarian offers a wrong volume. No posted result gives it.
- That the 22 pairs' books are all known to Hardcover.
