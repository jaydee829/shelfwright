# Genres in the candidate search, and the Critic's part in fit to the reader (GH #334)

Design. Status: draft for owner approval (2026-12-26). This is the third version of the day:
- The first draft put eight questions to the owner.
- The second took in his answers to four of them.
- This one records his answers to the other four ("335: all four as recommended", PR #335
  comment 8097701871). It also closes the gaps a builder's check of the second version found.

One question is waiting for him (see "Waiting for the owner"). Nothing is built, and nothing here
changes the app, its data or its prompts.

Items marked **(owner, 2026-12-26)** are his answers and are not reopened. Items marked
**(owner)** are his earlier words on issue #334. Items marked **(call)** are the author's
choices; correct any of them.

Evidence markers:
- **[V `path:line`]** read in the code at that place on `origin/main` (c0f44c3), or on a named
  branch: `feat/258-eval-reader-profile` (5f94d53, draft PR #324), `feat/300-series-order`
  (PR #333), or `docs/182-conversation-state-design` (PR #269).
- **[M `file`]** measured by the author on 2026-12-26 on the local eval template database
  `eval_base_20261215`, a copy of the production catalog taken on 2026-12-15.
  - Every query was read-only (`default_transaction_read_only=on`) and used catalog tables only
    (`works`, `work_tropes`, `tropes`, `work_style_tags`). No reader table was read.
  - No model or embedding call was made. Where a search needed a target vector, the stored
    embeddings of existing tropes were used.
  - The made-up reader's books come from its persona file on PR #324, matched to catalog works by
    title.
  - The SQL, the scripts and their outputs are in the author's scratch folder `design-334/`,
    listed in the appendix. Production was not measured.
- **[R]** read in a posted result or note (an issue, a PR body, an ADR), named there.
- **[I]** the author's inference, not checked by running anything. **[A]** assumed or
  remembered, not checked.

What was run:
- The read-only catalog queries above.
- `EXPLAIN ANALYZE` timings of today's search statement and of the proposed one, for a rare genre
  and a common one.
- Python scripts that read the query output with the repo's own pure functions
  (`etl/trope_predicate.is_fallback_trope_name`, `reader_profile/ranking.genre_counts`,
  `ranking.rank_items`, `ranking.baseline`).

Not run: any test, any model call, any embedding request, any request to Hardcover, Google Books
or Open Library, any eval run, anything against production.

Words used here:
- A **work** is one book as the catalog knows it. Its **genres** are the text tags stored in
  `works.genres`, cleaned on the way in by `etl/tag_cleaning.clean_genres`.
- A **kind** is what a reader means by "a history book" or "science fiction": a reader's word,
  not a stored tag.
- A **trope** is a narrative pattern linked to a work (`work_tropes`), with an embedding. A
  **fallback trope** is a genre or mood stored as a trope row, because the work had no real tropes
  when it was saved (`etl/persist.py`).
- The agents:
  - The **Librarian** is the chat agent the reader talks to.
  - The **Analyst** turns the request into search targets.
  - The **Critic** ranks candidates.
  - The **Explorer** searches the web.
- The **candidate search** is `search_internal_database`. The tool the Librarian and the Critic
  call, `get_recommendation_candidates`, wraps it.
- The **pool** is the set of works the search ranks before it cuts the list to the number asked
  for (`limit`).
- The **reader profile** is what `get_reader_profile` gives the Analyst when the switch
  `CHAT_READER_PROFILE` is on (ADR-103; off in production).
- A **switch** is an off-by-default setting read when the agents are built (`agents/switches.py`).
- The **eval** is the Librarian eval suite (ADR-095, ADR-106, ADR-108): scripted conversations
  with made-up readers, scored by code and by a judge.
- The **`rare_kind` reader** is the made-up `book_club_rare_kind`, added on PR #324: 28 science
  fiction and fantasy novels, 24 of them rated one or two stars, and 20 narrative history books, 19
  of them rated four or five. 41 of its 48 books were read within the last two years [M `12`]. Its
  three cases are tagged `rare_kind` and are expected to fail today.

## Questions for the owner

### Settled (2026-12-26)

1. **Do wanted genres restrict the pool, or only move matching books up?** Owner: "Move only".
   **(owner, 2026-12-26)**
   - Genres re-rank; they never remove a book from the candidates.
   - Today's pool is cut before any ranking could use genres. So the genre signal enters the score
     that forms the pool (see "Where the genre signal enters").
2. **The stored genre tags as they are, or a small set of kinds?** Owner: "I think we can leave it
   be for the Analyst?" **(owner, 2026-12-26; tentative)**
   - No canonical kinds in this slice. The Analyst names genres from a closed list read from the
     catalog.
   - Tags are matched in a folded form, so run-together spellings join their spaced form.
   - The numbers support leaving the tags as they are (see "Is leaving the tags as they are
     enough?"), so the mapping is not put back to him.
3. **Is fiction versus non-fiction a first cut of its own?** Owner: "No, it just highlights
   something the critic should catch and should change the ordering." **(owner, 2026-12-26)**
4. **Is a genre ever avoided when the reader has not asked?** Owner: "Not intentionally by the
   Analyst, only through reranking, the Critic might though." **(owner, 2026-12-26)**
5. **Who supplies the genres?** Owner: as recommended. **(owner, 2026-12-26)**
   - The Analyst supplies them, in a new `genres` field, from the reader profile with genre counts.
   - The Librarian may also pass genres the reader names.
6. **How is it measured, and what switches it on?** Owner: as recommended. **(owner, 2026-12-26)**
   - A new switch, `CHAT_GENRE_SEARCH`, off by default.
   - It is compared as profile on plus genre search on, against profile on alone, on one revision.
   - It is switched on when the three `rare_kind` cases pass in most repeats, the `rated_low` cases
     are not worse, and no other code scorer is worse beyond the noise the paired comparison
     reports (ADR-106).
   - The cost needs his word separately (see "How it is measured").
7. **Order of the two changes.** Owner: as recommended. **(owner, 2026-12-26)** Genre search
   comes first, then the reader-aware Critic, each behind its own switch.
8. **The genre-as-trope fallback rows.** Owner: as recommended. **(owner, 2026-12-26)** They are
   left alone. Cleaning them up is a later job, with the existing prune, after a read-only count
   on production.

### Waiting for the owner

9. **Genre search with the reader profile off.** In production the profile is off. With it off,
   the Analyst holds `get_user_trope_preferences`, which reports no genres at all
   [V `agents/services.py:174-179`; `mcp/server.py:1754`]. Without the profile:
   - genres can come only from the reader's own words;
   - a reader like `rare_kind`, who names no kind, gets nothing from genre search;
   - the planned comparison (both sides with the profile on) says nothing about genre search with
     the profile off.

   The coordinator is putting this to the owner on the PR, with a recommendation: genre search
   takes effect only together with the reader profile, enforced in code. This design is written so
   that either answer fits; see "If the owner's answer to question 9 is yes / no".

## Intent and why

A reader who wants a history book should be offered history. Today the catalog search cannot be
asked for a kind of book. It matches the tropes and styles the Analyst writes, and a trope that
history books carry is carried by many novels too. So the common kind comes back, whatever is
asked for.

The owner: "Adding in genres would narrow things." and "Maybe we need to add in the genre piece now
as opposed to later?" **(owner)** He also named the structural problem behind it: "tropes go into
non fiction works and that isn't really the right structure but I've let it go because it's still
somewhat informative." **(owner)**

His question about the Critic widens the design: "What is the Critics role in this? Shouldn't it be
looking at suggestion from the Analyst and saying 'they don't like fantasy, don't suggest that'?
Whereas the Analyst is much more open, allowing the discovery of new things the reader might not
know they like?" **(owner)**

## Today, traced through the code

### The candidate search

- **The signature.** `search_internal_database(target_tropes, target_styles, limit, exclude_tropes,
  exclude_styles)` returns a list of rows [V `src/agentic_librarian/mcp/server.py:231-238`]. There
  is no genre argument.
- **Trope arm.**
  - The target texts are embedded and averaged.
  - The 20 approved, embedded tropes nearest that average are found (`_POOL_NEAREST_TAGS = 20`).
  - Works linked to them are scored by their best link: cosine distance times a penalty for low
    link relevance.
  - The best `limit x 3` are kept (`_POOL_OVERFETCH = 3`)
    [V `server.py:122-123`, `:128-142`, `:267-281`].
  - A work linked to none of the 20 tropes cannot enter the pool, however good a fit it is.
- **Style arm.**
  - Requested styles are mapped to vocabulary tags.
  - Tagged works are ranked and cut in Python [V `style_vocab/reads.py:413-445`].
  - Its best `limit x 3` are merged with the trope arm's, keeping each work's best score
    [V `server.py:283-291`, `:156-163`].
- **Exclusions.**
  - Each negative target is embedded, and every candidate's best distance to it is measured.
  - A candidate is dropped when its distance to a negative is at or below its positive score
    (`neg <= pos`).
  - A near miss is ranked last [V `server.py:166-187`, `:296-311`].
- **The cut.** The surviving candidates, ordered by score, are cut to `limit` [V `server.py:311`].
- **What is held back, and where.**
  - Inside the ranking statements, before their limits: books on the To Read list, dismissed and
    recently pitched [V `server.py:261-265`, `:140-141`].
  - **Books the reader read recently are not held back by the search.**
    `get_recommendation_candidates` drops books finished less than two years ago *after* the search
    has cut to `limit` [V `agents/candidates.py:92-115`]. So each such book uses up a place.
  - The Critic's direct `search_internal_database` never drops them [V `server.py:231-338`].
- **Output.** Each row carries `id`, `title`, `authors`, `genres`, `description` and `tropes`.
  `genres` is not read anywhere in the ranking [V `server.py:327-338`].
- **Storage.** `works.genres` is a text array with no index [V `db/models.py:105`;
  `alembic/versions/6c2cdc370222_baseline_pre_multi_user_schema.py:63`]. Works have no embedding.

### Who calls it with what

- **The Analyst** answers in a fixed shape, `Targets`: `tropes`, `styles` and
  `session_constraints` [V `agents/schemas.py:8-15`]. `Targets` is set as the Analyst's
  `output_schema` [V `agents/services.py:186`].
- **The Librarian** is told to call the Analyst, then `get_recommendation_candidates` "with the
  targets" [V `agents/prompt_files/librarian.md:28-33`]. So the targets reach the search only
  through the Librarian's copy of them.
- **The Critic** is told to call `get_recommendation_candidates` "with the target tropes and
  styles" it was handed [V `agents/prompt_files/critic.md:6-9`]. That is a second copy in prose.
- **The one-shot pipeline** is the only place that wires the Analyst's answer into the search in
  code [V `agents/candidates.py:42-65`].
- **The candidate view.** `_candidate_view` copies six fixed keys from each search row
  [V `agents/candidates.py:68-77`].
- **How a result is recorded.**
  - `search_internal_database`'s list is recorded by ADK as `{"result": [...]}`, and the eval
    reads it in that shape [V branch `evals/scorers.py:1365-1396`].
  - `get_recommendation_candidates` returns a dict.
- **Where the tools are declared.** There are four places, and they are not kept in step the same
  way:
  - **ADK** builds declarations from each function's signature and docstring. They are pinned in
    `test/data/chat/adk_mesh_declarations.json`, plus `adk_mesh_declarations_reader_profile.json`
    for the Analyst with the profile on [V `test/unit/test_adk_mesh_declarations.py:1-43`].
  - **The tool registry** (`agents/tool_registry.py`) lists the tools again for other backends.
    `agent_tools()` follows `CHAT_READER_PROFILE` [V `tool_registry.py:94-136`]. Its drift test
    compares it with ADK only [V `test/unit/test_tool_registry.py:1-40`].
  - **The Claude backend** has hand-written JSON schemas, not signatures
    [V `agents/backends/claude_tools.py:46-93`].
  - **The FastMCP server** registers each function with `@mcp.tool()` at import [V `server.py:231`,
    `:703`].
  - Prompt files are pinned by hash in `agents/prompt_files/manifest.json`.

### Genres in the reader profile

- With `CHAT_READER_PROFILE` on, the Analyst reads one profile [V `reader_profile/ranking.py:370-422`]:
  - up to 15 tropes, each with `books`, `liked` and `rated_low`;
  - up to 6 genres (`MAX_GENRES = 6`), with a book count only;
  - style tags.
- The whole profile is capped at 2,400 characters by `cap_size`, which drops the lowest entry of
  the longest list first [V `ranking.py:57-63`, `:340-367`].
- `get_reader_profile`'s docstring says "genres: what they read most, with book counts; not what
  they liked" [V `server.py:1825-1836`]. The Analyst's instruction says "genres says what the
  reader reads most, not what they liked" [V `agents/prompt_files/analyst_profile.md:30`]. Both
  become false once genres carry ratings, so both need a switched variant.
- `basis` takes the values `ratings`, `reads_only` and `thin` [V `ranking.py:67-69`].

### The genre-as-trope fallback

- When a work is saved with no real tropes, its cleaned genres and moods are written as trope rows
  [V `etl/persist.py:642-675`].
- Those rows are approved and embedded at once, so they take part in the trope arm
  [V `scouts/trope_manager.py:95-119`].
- A row is a fallback exactly when its cleaned name is part of the work's own genres and moods
  [V `etl/trope_predicate.py:16-23`].

### How genre tags are cleaned

- `clean_genres` reduces a BISAC path to its deepest segment, maps known spellings to one form,
  splits known combinations, and drops "Fiction" when a more specific genre remains
  [V `etl/tag_cleaning.py:30-38`, `:81-89`; `etl/tag_maps.py:52-65`, `:96-97`].
- "historical fiction" becomes `Historical`, a different tag from `History` [V `tag_maps.py:38`].
- An unknown tag is kept, in title case [V `tag_cleaning.py:67`]. This is why the long tail and the
  run-together spellings ("Fantasyromance") exist.

### The Critic today

- **Its instruction** [V `agents/prompt_files/critic.md:5-34`]:
  - get candidates for the target tropes and styles;
  - read details and check re-reads;
  - "Rank candidates by similarity to Target Vibes";
  - treat session constraints as hard filters;
  - apply the series rule;
  - justify each pick from its tropes;
  - recommend three, or fewer if fewer are sound.
- **Its tools:** `search_internal_database`, `get_work_details`, `check_reading_history` and
  `get_recommendation_candidates` [V `agents/services.py:244-249`].
  - `check_reading_history` gives the reader's rating of one named book [V `server.py:586-594`].
  - No tool gives the reader's record for a kind, a trope or a style.
- **Its answer** is prose in the web chat. It is the `CriticVerdict` JSON (`recommendation` and
  `picks`) only when `CHAT_CRITIC_VERDICT` is on, or in the one-shot pipeline
  [V `agents/services.py:345-346`; `agents/schemas.py:30-48`].
- **So the Critic judges fit to the targets, not fit to the reader.** The reader's low-rated kinds
  act only through the Analyst's choice of targets, and nothing after that checks a pick against
  them.
- **In the web chat the Critic is optional.** The Librarian may rank and present without it
  [V `services.py:320-330`; `librarian.md:30-35`].
- **What the first look showed** [R PR #324, ADR-108 residuals]. With the profile on, the Analyst
  chose the history books' tropes. The picks still came back science fiction and fantasy in all
  three cases.

## What the catalog holds (measured)

All numbers are from the template [M], a catalog of 1,186 works. Production may differ.

### Genre tags

| Measure | Value |
|---|---|
| Distinct genre tags | 505 |
| Tags on exactly 1 work | 325 |
| Tags on 2 to 4 works | 103 |
| Tags on 5 or more works | 77, carrying 3,955 of the 4,546 tag uses (87%) |
| The same, after folding spellings (lower case, letters and digits only) | 76 keys on 5 or more works |
| Works with no genre | 63 (5%) |
| Genres per work | 1 genre: 373 works; 2 to 9: 733; 10 or 11: 17 |

- **The largest tags:** Fantasy 576, Adventure 418, Science Fiction 376, Young Adult 251,
  Fiction 241, Thriller 198, Mystery 178 and Romance 171 [M `01`].
- **The smaller kinds:** History 59, Historical 27, Nonfiction 17, Biography 14 [M `01`].
- **Run-together spellings are on the five-or-more list.** Fantasyromance (10 works), Youngadult (8)
  and Enemiestolovers (7) are each on five or more works.
- **Folding joins 12 spelling pairs** [M `15`]. Examples:
  - Fantasy Romance (23) with Fantasyromance (10);
  - Young Adult (251) with Youngadult (8);
  - Biography & Autobiography (5) with Biography Autobiography (4);
  - High Fantasy (27) with Highfantasy (3).
- **The tail is noise of every sort** [M `02`]:
  - places ("Boston Mass");
  - cast ("Albinos And Albinism");
  - whole BISAC strings ("Action Adventure Epic Fantasy Fiction Horror Humorous");
  - reading-list labels ("To Read", "Bookclub").

### Overlaps

- **Fantasy with science fiction.** Of the 376 works tagged Science Fiction, 354 are also tagged
  Fantasy [M `06`]. That is the eval's note that much science fiction is filed as Fantasy, in
  numbers.
- **Overlaps by tag pattern** [M `04`]:
  - fantasy and science fiction: 357;
  - fantasy and romance: 145;
  - fantasy and mystery/crime/thriller: 106;
  - fantasy and history: 17;
  - science fiction and history: 10.

### History and non-fiction

- **History.**
  - 59 works are tagged History. 40 of them carry no science fiction or fantasy tag.
  - Read by title, about half are narrative history and the rest are novels
    (*Ancillary Justice*, *Outlander*, three Discworld novels) [M `05`; I by title].
- **Non-fiction.**
  - 21 works look non-fiction by their tags, and all 21 carry real tropes (median 7) [M `04`].
  - Of the 25 works tagged Nonfiction or Juvenile Nonfiction, 7 are novels.
  - *The Hot Zone*, non-fiction, is tagged Science Fiction [M `05`].

### Fallback rows

No work relies on fallback rows alone. 133 works carry 459 fallback links beside their real tropes
[M `04`, `06`].

### The `rare_kind` reader's profile genres, as the profile would rank them

- **Today's list** (by count, the first 6): Fantasy 28, Science Fiction 27, Adventure 26, History 21,
  War 20, Space 19 [M `07`].
- **Ranked by the repo's `rank_items`**, as tropes are, with no catalog comparison (baseline
  2.83) [M `12`]:

| Rank | Genre | Books | Liked | Rated low |
|---|---|---|---|---|
| 1 | History | 21 | 19 | 1 |
| 2 | Adventure | 26 | 3 | 20 |
| 3 | War | 20 | 6 | 13 |
| 4 | Fantasy | 28 | 0 | 24 |
| 5 | Science Fiction | 27 | 0 | 23 |
| 6 | Space | 19 | 0 | 16 |
| 7 | Nonfiction | 7 | 7 | 0 |
| 8 | Young Adult | 12 | 1 | 10 |
| 9 | Biography | 5 | 5 | 0 |

- **History leads, but Fantasy is fourth, not last.** `rank_items` ranks by reader share times the
  rating modifier, so a low-rated kind read often still ranks high. The `liked` and `rated_low`
  counts are what tell the Analyst which is which.
- **With the catalog comparison** that tropes use, rare tags crowd the top. Among the first six are
  "Biography Autobiography" (2 books) and "Human Alien Encounters" (2 books, both rated low)
  [M `12`]. So genres are ranked with no catalog comparison **(call)**.
- **The cap of six** cuts Nonfiction (7th) and Biography (9th). So the best measured target set
  (History, Biography, Nonfiction) cannot come from the profile as capped.

## Why "move only" fails if it is applied after the pool (measured)

**The targets.** The five approved tropes most common on the `rare_kind` reader's liked history
books, with their stored embeddings averaged [M `08`]:
- "The Brilliant Commander / Mentor Figure";
- "Internal Schism / Factionalism Among Former Allies";
- "Dual/Parallel Timeline Narrative";
- "Sworn Brotherhood";
- "The Pioneer / Frontier Spirit".

That stands in for the Analyst's free text, which would be embedded. It shows the mechanism, not
the exact pool [I].

**With the reader's own books left out** (first measurement) [M `08`, `10`]:
- 328 works are linked to the 20 nearest tropes: 167 science fiction or fantasy, 15 History.
- Of the 38 History works the reader has not read, 23 are linked to none of the 20 nearest tropes.
- The reachable History works rank 4, 75, 84, 118, 125, 145, 193, 198, 199, 234, 248, 251, 267,
  298 and 312.

| Pool size, today's order | History works in it | Of them with no science fiction or fantasy tag |
|---|---|---|
| 30 (today: limit 10 x 3) | 1 | 1 |
| 100 | 3 | 2 |
| 150 | 6 | 3 |
| 328 (all reachable) | 15 | 11 |

**With the reader's own books in, as the real path has them** (re-run after the builder's check)
[M `13`].
- The real path ranks the reader's books with the rest, cuts to 10, then drops books read within
  two years. 41 of the reader's 48 books were read within two years.
- The liked history books carry exactly the target tropes and the History tag.

| Variant (top 10 by score) | Read within 2 years, dropped after the cut | Candidates left | History among them | History with no science fiction or fantasy tag | Science fiction or fantasy tag |
|---|---|---|---|---|---|
| S0 today | 2 | 8 | 1 | 1 | 3 |
| S1 genre factor 0.8, recent reads dropped after the cut (as today) | 5 | 5 | 5 (1 a re-read) | 3 | 2 |
| **S2 genre factor 0.8, recent reads held back inside the statement** | 0 | 10 | 8 (1 a re-read) | 5 | 3 |
| S2b no factor, recent reads held back inside | 0 | 10 | 1 | 1 | 5 |
| S2c factor 0.9, recent reads held back inside | 0 | 10 | 5 (1 a re-read) | 3 | 3 |
| S2d factor 0.7, recent reads held back inside | 0 | 10 | 10 (1 a re-read) | 7 | 3 |

**What this shows.**
- **Re-ranking after today's pool cannot work.** The pool of 30 holds one history book.
- **The factor alone (S1) works, but halves the list.** Five of the top ten are the reader's own
  recent reads, pulled up by the factor and then dropped. It has 5 candidates where today has 8.
- **Holding back recent reads alone (S2b) changes nothing for history.**
- **Together (S2) the list is full:** 8 of 10 are history, 5 of them with no science fiction or
  fantasy tag.
- **The re-run gives eight history works, against the first measurement's seven.** One of the
  eight is the reader's own re-read candidate (*Victory at Yorktown*, read more than two years
  ago), which the candidate tool lists as a re-read.
- **The cost of the factor** is the reader's books crowding in. That is answered by holding them
  back inside the statement.

## The chosen design, slice 1: genre search

### Where the genre signal enters

**Three ways to make "move only" work** were compared:
- **(a) One statement.** A genre term in the score of the statement that forms the pool, with the
  reach widened for wanted works.
- **(b) A wider pool.** Raise the over-fetch.
- **(c) A separate genre arm** with its own limit.

**(b) is out.** It never reaches the 23 History works outside the 20 nearest tropes.

**(a) and (c) do not give the same pool.** (c) has two limits (30 from the trope arm plus 30 from
the genre arm), and (a) has one (30). Behind exclusions this matters: (c) keeps more spare
candidates when a stated exclusion drops some, and (a) can run short sooner.

**Recommended: (a), one statement (call).**
- One limit and one order are simpler to reason about and to pin in a compiled-SQL test.
- A search with a stated exclusion that drops much of the pool can return fewer than `limit`, as
  today. That is named under "Residual risks".

**The trope statement, with genres matched:**

```sql
-- 1. Pre-query, same session, before the ranking: which requested keys exist, and which works carry them.
SELECT w.id, regexp_replace(lower(g), '[^0-9a-z]', '', 'g') AS key
FROM works w, unnest(w.genres) g
WHERE regexp_replace(lower(g), '[^0-9a-z]', '', 'g') = ANY(:asked_keys);
-- matched keys = the distinct keys returned; unknown = asked keys not among them;
-- :wanted_ids = the distinct ids returned (empty: step 2 is today's statement, unchanged).

-- 2. The trope statement.
SELECT wt.work_id,
       min((t.embedding <=> :target) * (2.0 - wt.relevance_score)) AS raw_score,
       min((t.embedding <=> :target) * (2.0 - wt.relevance_score))
         * CASE WHEN wt.work_id = ANY(:wanted_ids) THEN :genre_factor ELSE 1.0 END AS score
FROM work_tropes wt JOIN tropes t ON t.id = wt.trope_id
WHERE (wt.trope_id IN (:nearest_20) OR wt.work_id = ANY(:wanted_ids))
  AND t.embedding IS NOT NULL AND t.status = 'approved'
  AND wt.work_id NOT IN (:held_back)          -- To Read, dismissed, pitched recently (as today)
  AND wt.work_id NOT IN (:read_recently)      -- new under the switch: finished < 2 years ago
GROUP BY wt.work_id
ORDER BY score, wt.work_id
LIMIT :pool_limit
```

**Each part, decided:**
- **Matched genres.** A requested genre is folded (lower case, letters and digits only) and
  compared with the folded form of every tag on any work.
  - The pre-query (step 1) finds which requested keys exist and which works carry them, so the
    fold runs once and the trope statement works on an id list. The fold costs 8 to 9 ms on the
    template [M `16`].
  - **Unknown** means a requested genre whose folded form matches no tag on any work. The closed
    list shown to the Analyst is guidance, not the matching set, so a genre the reader names that
    is in the catalog but not on the list still matches.
- **No genre matched, or none given.** The statement is today's statement, byte for byte: no `OR`
  branch, no factor, no `raw_score` column, no recent-reads filter. A compiled-SQL test pins this.
- **Genres with no target tropes and no target styles.** The search returns `[]`, as today.
  Genres move works; they do not form a search alone. The tool's docstring (in the variant) says so.
- **Genres with styles and no tropes.** The style arm alone, with the factor (below).
- **Recent reads.** With genres matched, books the reader finished less than two years ago are held
  back inside the statement. This is the same rule `curate_candidates` applies afterwards
  (`reread_eligibility`) [V `agents/candidates.py:108-115`]. It applies to the Critic's direct
  search too.
  - Why: measured above. The factor pulls the reader's own liked books to the top, and the
    after-cut drop then leaves half a list.
  - **(call)** It is done only under the switch, so the switch-off path stays byte-identical.
  - The after-cut drop takes places from every search, with or without genres. Fixing it for all
    searches would be a separate small change, and the owner may want it on its own. It is not
    assumed here.
- **The factor.** 0.8 is a starting value **(call)**, pinned in one constant (`GENRE_FACTOR`).
  - With recent reads held back, 0.9 gave 5 history works in the top ten, 0.8 gave 8 and 0.7 gave
    10 [M `13`].
  - 0.8 keeps room for the non-wanted works that fit the tropes best (two thrillers in S2), which
    is what "move only" is for.
- **Exclusions judge the raw score.** `_apply_exclusions` drops a candidate when `neg <= pos`
  [V `server.py:166-187`]. A factored (smaller) positive score would let a wanted work survive an
  exclusion it fails today. So the statement returns both scores: exclusions are judged on
  `raw_score` (exactly today's rule), and the order uses `score`.
- **The style arm.** The factor is applied inside `rank_tagged_works`, before its cut, not after
  the merge **(call)**.
  - The wanted set is passed in. Wanted works' distances are multiplied by the factor, and among
    equal distances wanted works come first. Then the arm cuts to `limit x 3`.
  - A work carrying every requested style has distance 0 [V `style_vocab/reads.py:413-445`], and 0
    times any factor is 0. So a wanted work can tie an exact style match, never pass it. On a tie
    the wanted work goes first. Nothing is removed.
  - Style exclusions are judged on the unfactored distance, as for tropes.

**Latency** (template, three runs each, including the target-vector arithmetic) [M `11`, `14`, `16`]:

| Statement | Time |
|---|---|
| Today's trope statement | 9 to 15 ms |
| Trope statement with History (59 works), wanted set computed inline with a case-folded match | 19 to 28 ms |
| The same with Fantasy (576 works) | 51 to 74 ms |
| The same with the fold (regexp) inside the statement: History / Fantasy | 25 to 43 ms / 54 to 81 ms |
| Pre-query with the fold (step 1) | 8 to 9 ms |

The specified shape (a pre-query, then an id list in the statement) was not timed as such. It
should cost about the pre-query plus the inline rows: roughly 30 to 35 ms for History and 60 to
85 ms for Fantasy, against 9 to 15 ms today [I].

- **A common genre costs most,** because every trope of 576 works is scored [I]. It is also the
  case where widening the reach helps least, since common kinds are already reachable [I].
- **(call)** Accept it for 1,200 works, and record the timing in the eval's cost-and-speed figures.
- If the catalog grows tenfold, the steps are an index on the folded tags and scoring only the
  wanted works' nearest tropes.

### What the search returns

- **`search_internal_database`** keeps returning a list. The eval reads it as `{"result": [...]}`,
  so the list is not wrapped in a dict.
  - When genres matched, each row gains `in_wanted_genres` (true or false).
  - With no genres matched, rows are as today, byte for byte.
  - Unknown genres cannot be carried in a list. They are logged, with counts only.
- **`get_recommendation_candidates`** (a dict) gains `unknown_genres` at the top level, only when
  non-empty. `curate_candidates` gains `target_genres` and passes it to the search.
  `_candidate_view` copies `in_wanted_genres` when the row has it, and only then.
- **The Critic's direct search** sees `in_wanted_genres` but not `unknown_genres`. That is a named
  residual.
- **The one-shot pipeline** (`extract_candidate_ids`) is unchanged in slice 1. Under the switch its
  Analyst may return `genres`, which it ignores, so its search is today's. It is not measured by
  the eval.

### Who supplies the genres (settled, question 5)

- **The Analyst.** Under the switch, its answer shape is a variant of `Targets` with
  `genres: list[str]`, described as "kinds of book the reader wants, as exact genre tags from the
  list". There is no field for genres to avoid (question 4).
- **The reader profile.** Under the switch, its genre entries are ranked by `rank_items` with no
  catalog comparison, and carry `liked` and `rated_low`.
  - **(call)** `MAX_GENRES` goes from 6 to 8 under the switch, which brings Nonfiction in.
  - Biography stays out at 9th. The Analyst may still add it from the closed list: the instruction
    names neighbouring genres.
  - **Expected list for the `rare_kind` reader:** History, Adventure, War, Fantasy, Science Fiction,
    Space, Nonfiction, Young Adult, each with its counts [M `12`].
  - Longer genre entries can push tropes out under `cap_size`, which drops from the longest list
    first. **(call)** `MAX_PROFILE_CHARS` goes from 2,400 to 2,700 under the switch, and a unit test
    asserts that the `rare_kind` profile keeps all 15 tropes.
- **The Analyst's instruction (variant).** It gains the closed list and three lines:
  - name genres when the request or the profile shows a kind the reader wants;
  - prefer genres with more liked than rated low (for this reader, History and Nonfiction);
  - never write a genre only because it is common in the catalog, and never an umbrella tag
    (below) unless the reader asks for it.
- **The Librarian** copies the Analyst's genres into its candidate search, and may pass genres the
  reader names. Its instruction (variant) gains half a line in the delegation step.
- **The Critic** calls `get_recommendation_candidates` itself [V `critic.md:6-9`]. Its instruction
  (variant) gains "and genres", so the genres the Librarian hands it reach its searches too.
- **The residual.** Genres reach a search only after surviving one prose copy (Analyst to
  Librarian), or two (Analyst to Librarian to Critic). The eval counts each agent's searches
  separately. A dropped genre gives today's search, never a worse one.

### The closed genre list

- **Where it lives.** It is a cached read from the catalog, through the same per-process cache
  machinery that serves the approved style tags (`agents/style_tags.py`, ADR-094): one query per
  instance every five minutes, a seed list when the database has not answered, and never a failed
  turn **(call)**.
- **What it holds.** Folded tag keys on 5 or more works (76 today [M `15`]), each shown in its most
  common spelling, minus a short deny list.
- **The deny list.** Umbrella and audience tags that are on works of every kind: Fiction, Young
  Adult, Adult, Juvenile Fiction, Juvenile Nonfiction **(call)**. Juvenile Nonfiction is denied
  because it sits on novels such as *A Dance with Dragons* [M `05`].
- **Mood-like tags** (Dark, Spicy, Friendship) are kept. They are on few works, and the instruction
  steers the Analyst to kinds.
- **The cost of a catalog-read list.** The Analyst's rendered instruction depends on the catalog,
  so its hash varies with it.
  - In the eval the template is fixed, so the list is stable for a template. A new template changes
    the instruction, as a new style vocabulary already does [I].
  - The pinned snapshot test renders from the seed list.
  - The alternative, a constant, would drift from the catalog without notice.

### Is leaving the tags as they are enough? (question 2, tentative)

**Yes, for this purpose.**
- With the tags as stored, the wanted kind went from 1 to 8 of the top ten for this reader (S2)
  [M `13`].
- What goes wrong is wrong tags on single works:
  - three of the eight history works carry a science fiction or fantasy tag;
  - one of those, *The Sea Hunters II*, is non-fiction tagged Science Fiction;
  - History is on about thirty novels [M `05`].
- A map from tag to kind would carry those errors through unchanged.
- The spelling problem is solved by folding, not by a map.
- If the first look shows the Analyst choosing tags badly, a map comes back to the owner with the
  eval's numbers.

### How the switch keeps production unchanged

The pattern is `CHAT_READER_PROFILE`'s [V `agents/services.py:166-188`; `tool_registry.py:121-136`]:
a variant chosen when the mesh is built, under the same tool name.

**The variants** (each chosen when `CHAT_GENRE_SEARCH` is on):

| What | Off (today, unchanged) | On (variant) |
|---|---|---|
| `search_internal_database` and `get_recommendation_candidates` | today's functions, still registered with FastMCP | two new functions with `target_genres`, with `__name__` set to the original names so ADK declares them under those names; not registered with FastMCP |
| `get_reader_profile` | today's function and docstring | a variant with the genre counts and a corrected docstring, under the same name |
| Analyst answer shape | `Targets` | `TargetsWithGenres`, `Targets` plus `genres` |
| Analyst instruction | `analyst_profile.md` (or `analyst.md`, question 9) | new file `analyst_profile_genres.md`, version 1, with line 30 rewritten and the genre list |
| Librarian instruction | `librarian.md` version 4 | new file `librarian_genres.md`, version 1 (half a line added) |
| Critic instruction | `critic.md` | new file `critic_genres.md`, version 1 ("and genres") |
| Tool registry | `AGENT_TOOLS` | `agent_tools(genre_search=...)` returns the variants for the Librarian and the Critic |
| Claude backend | today's hand-written schemas | none in slice 1: the Claude backend keeps today's schemas, and a run with the switch on and the Claude backend is refused before it starts **(call)**. The Claude backend is not in production (#190), and the eval compares ADK runs. |

**How each is proven byte-identical with the switch off:**
- `test/data/chat/adk_mesh_declarations.json` and `adk_mesh_declarations_reader_profile.json` are
  unchanged, and their tests pass unchanged. That covers every declaration, instruction hash and
  output schema ADK sends [V `test_adk_mesh_declarations.py:1-43`].
- `agents/prompt_files/manifest.json` gains three new keys and changes none of the existing hashes.
- The registry's drift test passes with `AGENT_TOOLS` unchanged.
- The Claude backend's schemas file is unchanged.
- The FastMCP registration is unchanged: the variants are not decorated.
- The search's compiled SQL with no genres equals today's (unit test).
- `get_reader_profile`'s output with the switch off equals today's for a fixture reader (unit test).

**New pinned files:** `adk_mesh_declarations_genre_search.json` (the Librarian, Analyst and Critic
entries with the switch on), and, if the owner's answer to question 9 allows the switch with the
profile off, a second file for that combination. `_MESH_SWITCHES` gains the setting.

**Later switches multiply the variants.** The series Librarian slice (#300) changes the same
`Targets` class, `get_work_details`, `curate_candidates`, `critic.md` and the pinned declarations
[V `2026-12-23-series-and-position-design.md:1150-1182`]. Slice 2 (the Critic) changes
`critic.md` and the candidate rows. Independent switches over the same files need one variant per
combination of switches that may be on together, each pinned. The rule proposed here **(call)**:
- a switch that has been adopted is folded into the default before the next one touches the same
  file;
- until then, the switches in this design require the ones before them in the same files, enforced
  in code, so the combinations stay few.

### If the owner's answer to question 9 is yes / no

- **Yes (genre search only with the profile on).** `switches.genre_search_on()` is true only when
  both settings are on. One combination, one pinned file. The comparison as planned measures
  exactly what can be switched on.
- **No (genre search also with the profile off).** The Analyst with `analyst.md` gets a variant
  `analyst_genres.md`, with genres taken only from the request and the closed list. A second pinned
  file is needed. The comparison needs a third configuration (profile off, genres on) to say
  anything about that path, at about one more side's cost.

## Slice 2: the Critic judges fit to the reader

### The division of roles

| Stage | Its job | Where it lives |
|---|---|---|
| Analyst | Says what to look for, broadly; may add a stretch; never excludes a genre **(owner, 2026-12-26)** | model |
| Search | Supplies candidates; wanted genres move works up and pull them in; removes nothing for genre | code |
| Critic (or the Librarian when it ranks alone) | Judges each candidate for this reader; may rank lower or set aside, with a stated reason, a candidate of a kind the reader rates low; may keep a stated exception **(owner, 2026-12-26)** | model, reading data on each candidate |
| Presenting tool | Hard rules only (below) | code |

### What each candidate carries

With `CHAT_READER_AWARE_CRITIC` on, the candidate tool adds `reader_record` to each candidate.
- **How it is computed.** Once per tool call: one batched read of the reader's books, their
  ratings, genres, tropes and style tags (the profile's own reads, `reader_profile/reads.py`), then
  a lookup per candidate. Names and counts only.
  - `genres`: for each of the candidate's genres the reader has read at least once:
    `{genre, books, liked, rated_low}`, by ADR-103's baseline rule.
  - `tropes`: the same, for each trope the candidate already returns.
  - `styles`: the same, for each of its own style tags.
  - `basis`: `ratings`, `reads_only` or `thin`, as in the profile, so a thin record is read as weak.
- **Where else it appears.** `get_work_details` gains the same block, because the Critic can search
  directly.
- **Size.** For ten candidates this is a few hundred tokens [I].

### What the Critic may do, and how it is recorded

- **Rank lower or set aside, always with a reason** **(owner, 2026-12-26: "the Critic might
  though")**.
- **The setting-aside rule.** Set aside only on the reader's record: `rated_low` above `liked` and
  about half the books or more, the profile's own threshold [V `analyst_profile.md:24-27`]. Never
  on a single rating.
- **How it is recorded:**
  - **JSON mode** (`CHAT_CRITIC_VERDICT` on, and the one-shot pipeline): `CriticVerdict` gains
    `set_aside: [{work_id, reason}]`, with defaults on every field as its other fields have
    [V `agents/schemas.py:30-48`].
  - **Prose mode** (the web chat today): the instruction fixes one line per set-aside book,
    `Set aside: <title> - <reason>`, at the end of the answer, so the eval can read it.
- **The Librarian ranking alone.** Its instruction (the variant under the Critic switch) gains one
  line: read `reader_record`, and apply the same rule when it ranks without the Critic.
- **When the whole pool is set aside.**
  - The Critic already recommends fewer than three when fewer are sound [V `critic.md:31-34`].
  - The Librarian calls the Explorer when internal candidates are poor [V `librarian.md:36-38`].
  - The new line tells the Critic to say that candidates were set aside for the reader's record, so
    the Librarian goes to the Explorer rather than presenting them.

### What the presenting tool still enforces in code

- `present_recommendations` keeps its refusals:
  - the title check (ADR-073);
  - `cooldown`, `dismissed` and `already_read`;
  - the series-order refusal when #300's Librarian slice lands
    [V `2026-12-23-series-and-position-design.md:1175-1182`].
- A constraint the reader stated is enforced in code when PR #269's stored list exists.
- **Ratings are never a refusal there.** A book of a low-rated kind may be presented as a stated
  exception, or because the reader asked for it.

### Why complementary

- A reader-aware Critic can turn down a bad pick but cannot create a good one. Today the
  `rare_kind` reader's top ten holds one history book [M `13`, S0].
- Genre search fixes the pool. Then three of the top ten still carry a science fiction or fantasy
  tag (S2), and the Critic is the check on those.
- The residual of "move only" is exactly this: when too few books of the right kind score well, a
  book of the wrong kind can still be picked.

## Goals

1. A search can name wanted genres. Works of those genres move up and are pulled into the pool,
   and no work is removed for its genres.
2. The `rare_kind` reader's open request returns history, measured by the eval.
3. With the switch off, nothing changes. The proof is the pinned files and tests listed above.
4. Exclusions the reader stated behave exactly as today.
5. The Critic, or the Librarian when it ranks alone, sees for each candidate how this reader rated
   its genres, tropes and style, and records every book it sets aside with a reason (slice 2).
6. Each slice is measured on its own, on one revision.

## Non-goals

- A per-work fiction/non-fiction fact (question 3).
- Canonical kinds (question 2).
- A work-level embedding.
- Cleaning the genre tags.
- Genres to avoid as a search argument (question 4).
- Changing the fallback rows (question 8).
- The Claude backend and the one-shot pipeline in slice 1.

## Anti-goals (a failure even if it works)

- A genre removes a book in the search.
- A stated exclusion that drops a book today keeps it because the book's genre is wanted.
- The Critic sets a book aside with no recorded reason.
- Requests that name no genre change in any way.
- Genre search and the reader-aware Critic are measured together, so their effects cannot be told
  apart.

## Constraints

- **(owner, 2026-12-26)** Move only; stored tags; no fiction/non-fiction cut; the Analyst never
  excludes, and the Critic may; genre search first.
- The reader-profile rule: a low-rated kind must never become a search exclusion the reader did not
  ask for [V branch `evals/scorers.py:743-801`].
- A rule that must hold lives in code, not prose (ADR-073).
- An off switch reproduces production exactly (ADR-103).
- No database session is open during a network call (ADR-059).
- pg-only SQL is compile-inspected locally and executed in `db_integration` tests in CI.
- No new dependency, no migration.

## Testing

Per `docs/testing_strategy.md` and `CLAUDE.md`: TDD, with assertions on every promised side effect.

**Slice 1, unit:**
- **Matching.**
  - Genre matching: the fold ("Fantasyromance" matches "Fantasy Romance"); an unknown genre is
    reported; blank, non-text and string-for-list inputs are handled.
- **The statement.**
  - Compiled with `postgresql.dialect()`, with genres: the `OR` branch, the factor, both score
    columns, the held-back and recent-read filters before `LIMIT`.
  - With no genre matched or none given: byte-identical to today's SQL.
- **The probe for "move only", which measures the rule itself:**
  - every work outside the wanted genres keeps exactly its no-genre score;
  - no code path drops a work for its genres;
  - a work's place in or out of the result depends only on scores and the limit.
- **Exclusions on the raw score.** A wanted work that fails a stated exclusion today
  (`neg <= raw`) still fails with the factor, even though `neg > raw x 0.8`.
- **The style arm.** The factor applies before its cut; a wanted work ties an exact match and
  never passes it; style exclusions are judged unfactored.
- **The switch.** Every off-path proof listed under "How the switch keeps production unchanged";
  the on-path pinned in `adk_mesh_declarations_genre_search.json`.
- **The profile under the switch.** For the `rare_kind` persona's books as a fixture, the genre
  order is History, Adventure, War, Fantasy, Science Fiction, Space, Nonfiction, Young Adult, with
  their counts, and all 15 tropes are kept at 2,700 characters.
- **The candidate tool.** `in_wanted_genres` passes through `_candidate_view`; `unknown_genres`
  appears only when non-empty; rows without genres are unchanged.

**Slice 1, `db_integration` (CI):** the statement executed on Postgres against seeded works:
- a wanted work outside the 20 nearest tropes enters the pool;
- an unwanted work whose score beats a wanted one even after the factor still ranks above it;
- held-back and recently read works never appear.

**Slice 2, unit:**
- `reader_record` is computed once per call (a query count of one) and holds names and counts only.
- `CriticVerdict.set_aside` parses, with defaults.
- The prose line format is fixed by the instruction test.

## How it is measured

- **The target.** The three `rare_kind` cases, failing today on both sides
  [R ADR-108 residuals; V branch `evals/cases/generic.toml:289-309`, `:454-473`].
- **The eval PR, before slice 1.**
  - It is based on `main` **after PR #324 merges**, because the cases and scorers it edits exist
    only on that branch.
  - It contains:
    - a positive picks check, `must_have_genres` (at least one pick in the wanted kind, fragments
      `history`, `biograph`, `nonfiction`), on the `rare_kind` cases;
    - `genres_to_search`: the share of candidate searches carrying `target_genres`, reported
      separately for the Librarian's and the Critic's searches;
    - the share of returned candidates with `in_wanted_genres` true;
    - for slice 2, the count of set-aside books and whether each carried a reason.
  - New counts get `DIRECTIONS` entries of `None` (they count what happened; they are not better or
    worse) [V branch `evals/compare.py:62-84`].
  - It changes the case-set hash.
- **The switch in the eval.**
  - `CHAT_GENRE_SEARCH` is added to `CHAT_SWITCHES` and to `AMBIENT_SETTINGS`, so a run records it
    and refuses a stray setting [V branch `evals/config.py:53-60`, `:158`].
  - There are two configurations: `reader-profile.toml` (already on PR #324) as one side, and a new
    `genre-search.toml` (the same plus `CHAT_GENRE_SEARCH = "on"`).
  - The free preflight gains the profile's genre list with counts and the closed genre list for the
    reader.
- **What switches it on:** question 6, settled.
- **Cost: this needs the owner's word.**
  - By the suite's estimate each side is about $8.51, so two sides are $17.02 [R PR #324].
  - The owner's standing figure is $15 a comparison. He raised the run cap to $9 for the
    reader-profile comparison only.
  - At the first baseline's measured cost per step, a side would be nearer $3.76 (76 steps,
    3 repeats, $0.0165 a step).
  - The genre comparison should not start until he names the figure.

## Order of work

| In flight | What it touches | How it relates |
|---|---|---|
| #258 reader-profile comparison (PR #324) | the profile, eval cases | **Comes first.** Slice 1 depends on the profile and changes it behind its own switch. Building can run alongside; slice 1 merges after the comparison has run, and the eval PR comes after PR #324 merges. |
| #182 / PR #269 conversation state (not approved) | It does not change the search's argument list. It reads a stored list through a context variable inside `search_internal_database` and adds `applied_exclusions` to the results [V branch `docs/182-conversation-state-design`, design lines 234-260]. | The overlap is in the function body and in how exclusions are judged. If both land, stored exclusions must also be judged on the raw score, the same as in the rule above. Whichever merges second rebases and keeps that test. |
| #189 / #190 provider-neutral backend | the tool registry; the Claude backend's hand-written schemas | Slice 1 adds a registry variant. The Claude backend is refused with the switch on. Parallel. |
| #300 order-matters (PR #333) | series tables, a scout, a report | Does not touch the search. Parallel. |
| #300 series Librarian slice (designed) | `Targets`, `get_work_details`, `curate_candidates`, `critic.md`, the pinned declarations [V `2026-12-23-series-and-position-design.md:1150-1182`] | The same files and pinned snapshots. Independent switches need one variant per combination, so the rule under "Later switches multiply the variants" applies. Neither comparison includes the other's switch. |

Is the search's ranking statement about to be changed by another slice? No. #269 changes where
exclusions come from, and #300 changes curation after the search [I from both designs]. Slice 1 is
the only planned change to the ranking statement.

## Slices

1. **Slice 1: genre search.** It contains:
   - `target_genres`;
   - the genre term and widened reach in the trope statement, with recent reads held back inside
     it;
   - exclusions judged on the raw score;
   - the factor in the style arm before its cut;
   - `in_wanted_genres` and `unknown_genres`;
   - the Analyst's `genres` and the closed list;
   - the profile's genre counts (8 genres, 2,700 characters);
   - the Librarian and Critic instruction variants;
   - everything behind `CHAT_GENRE_SEARCH`, with the eval PR first.
2. **Slice 2: the reader-aware Critic**, behind `CHAT_READER_AWARE_CRITIC`: `reader_record`,
   `set_aside`, the prose line, and the Librarian's line for ranking alone.
3. **Later, each its own design if wanted:**
   - a map of tags to kinds;
   - a scout-decided fiction/non-fiction fact;
   - cleaning the genre tags;
   - pruning the 459 fallback links;
   - holding back recent reads in every search (a small change of its own, if the owner wants it);
   - a work-level embedding.

## Rollout

Each slice follows the same steps:
1. Build behind its switch, off in production.
2. CI.
3. The free first look.
4. The paired comparison, at the figure the owner names.
5. The owner reads the comparison.
6. Switching on in production is a separate go-ahead: an environment setting, with no migration and
   no data change.

## Residual risks

- **A book of the wrong kind can still be picked.** Three of the top ten carry a science fiction or
  fantasy tag even with genre search (S2) [M `13`]. Slice 2 is the check.
- **Tag noise.** About half of the History works are novels. The `rare_kind` cases can fail on
  noise in a right pool.
- **The factor is untuned.** The eval tunes it.
- **A common genre is slow.** About 60 to 85 ms for Fantasy on 1,200 works (estimated from parts),
  and it grows with the catalog.
- **One limit behind exclusions.** A stated exclusion that drops much of the pool can leave fewer
  than `limit`, as today.
- **Genres pass through prose.** One copy for the Librarian's search, two for the Critic's. Counted
  per agent.
- **The Critic's direct search does not see unknown genres.**
- **The stand-in targets are not the Analyst's.** The first look is the check.
- **Production may differ from the 2026-12-15 template.**
- **One made-up reader, three cases.**

## Appendix: the measurement files

These are in the author's scratch folder `design-334/` (not committed). Each has a `.sql` or `.py`
file and a `.out` file. All ran on `eval_base_20261215` with `default_transaction_read_only=on`.

| File | What it measures |
|---|---|
| `01_genre_overview` | tags, frequencies, genres per work |
| `02_tag_tail` | the tail |
| `03_export_works` with `03_works.jsonl` | per work: genres, moods, linked tropes |
| `04_analyse.py` | kinds, overlaps, non-fiction, fallback |
| `05_history_and_fallback` | History and Nonfiction works by title |
| `06_fallback_detail.py` | fallback links; what excluding Fantasy would take with it |
| `07_persona_genres.py` | the `rare_kind` persona's genres by count |
| `08_trope_arm_simulation`, `09_restricted_all_tropes` | the trope arm today and narrowed |
| `10_move_only` | History ranks by pool size; the genre arm and the factor, reader's books left out |
| `11_timing` | today's statement and the first proposed form |
| `12_profile_genre_rank.py` | the persona's genres under `rank_items`, with and without the catalog comparison |
| `13_with_reader_books` | the re-run with the reader's own books in, the after-cut drop, and recent reads held back inside the statement |
| `14_timing_specified` | a case-folded inline form for History and Fantasy, and a pre-query |
| `15_genre_list.py` | the folded closed list |
| `16_timing_folded` | the same as 14, with the regexp fold the design specifies |
