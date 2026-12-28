# Genres in the candidate search, and the Critic's part in fit to the reader (GH #334)

Design. Status: approved by the owner (2026-12-27); he answered all ten questions. Slice 1's search is
built and merged behind a switch that is off (PR #336; see "As built"), and so is its eval's side (PR
#338). The product side of slice 2 is built behind its own switch, off (PR #343; see "As built: slice
2"); its eval's side is not. The text describes the code as it was before slice 1.

Items marked **(owner, 2026-12-26)** are his answers and are not reopened. Items marked
**(owner)** are his earlier words on issue #334. Items marked **(call)** are the author's
choices; correct any of them.

Evidence markers:
- **[V `path:line`]** read in the code at that place on `origin/main` (c0f44c3), or on a named
  branch: `feat/258-eval-reader-profile` (5f94d53, PR #324)
  or `docs/182-conversation-state-design` (PR #269).
- **[M `file`]** measured by the author on 2026-12-26 on the local eval template database
  `eval_base_20261215`, a copy of the production catalog taken on 2026-12-15.
  - Every query was read-only (`default_transaction_read_only=on`) and used catalog tables only
    (`works`, `work_tropes`, `tropes`, `work_style_tags`). No reader table was read.
  - No model or embedding call was made. Where a search needed a target vector, the stored
    embeddings of existing tropes were used.
  - The made-up reader's books come from its persona file on PR #324, matched to catalog works by
    title.
  - The SQL, the scripts and their outputs are in the author's scratch folder `design-334/`,
    listed in Appendix B. Production was not measured.
- **[R]** read in a posted result or note (an issue, a PR body, an ADR), named there.
- **[I]** the author's inference, not checked by running anything. **[A]** assumed or
  remembered, not checked.

Not run: any test, any model call, any embedding request, any outside request, any eval run,
anything against production.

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
7. **Order of the two changes.** Owner: as recommended. **(owner, 2026-12-26)** Genre search
   comes first, then the reader-aware Critic, each behind its own switch.
8. **The genre-as-trope fallback rows.** Owner: as recommended. **(owner, 2026-12-26)** They are
   left alone. Cleaning them up is a later job, with the existing prune, after a read-only count
   on production.

9. **Should genre search take effect only when the reader profile is also on?** Owner: "yes".
   **(owner, 2026-12-26)**
   - Without the profile the Analyst has no genre counts [V `agents/services.py:174-179`], and the
     comparison has the profile on for both sides. So what goes live is what was measured.
   - `genre_search_on()` is true only when both settings are on. The eval refuses a configuration
     with genre search on and the profile off, before any charge: it would run as a plain baseline
     without saying so.
   - If the profile stays off after its own comparison, genre search cannot be switched on either.
10. **May the genre comparison cost up to $18?** Owner: "it's fine". **(owner, 2026-12-26)** The $9
    cap a side stays. The suite estimates $8.51 a side, $17.02 for two [R PR #324].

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
- **Fantasy also overlaps** romance on 145 works, mystery, crime or thriller on 106, and history on
  17 [M `04`].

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
- **The cap of six** cuts Nonfiction (7th) and Biography (9th).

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

**With the reader's own books left out** [M `08`, `10`]:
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

**With the reader's own books in, as the real path has them** [M `13`].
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
- **The factor alone (S1) halves the list:** the reader's own recent reads rise and are then dropped.
- **Holding back recent reads alone (S2b) changes nothing for history.**
- **Together (S2) the list is full,** and 8 of 10 are history, 5 of them with no science fiction or
  fantasy tag. One is the reader's own re-read candidate, *Victory at Yorktown*.

## The chosen design, slice 1: genre search

### Where the genre signal enters

Three ways to make "move only" work were compared:
- **(a) One statement:** a genre term in the score that forms the pool, with the reach widened to
  every trope of a wanted work. **Chosen (call).** One limit and one order are simpler to reason
  about and to pin in a test.
- **(b) A wider pool.** Out: it never reaches the 23 History works outside the 20 nearest tropes.
- **(c) A separate genre arm** with its own limit. It keeps more spare candidates behind a stated
  exclusion than (a), at the price of a second statement.

```sql
-- 1. Pre-query, same session: which asked keys exist, and which works carry them.
SELECT w.id, regexp_replace(lower(g), '[^0-9a-z]', '', 'g') AS key
FROM works w, unnest(w.genres) g
WHERE regexp_replace(lower(g), '[^0-9a-z]', '', 'g') = ANY(:asked_keys);

-- 2. The trope statement. :nearest_20 comes from today's nearest-tropes query, unchanged.
WITH d AS MATERIALIZED (            -- each trope's distance once, not once per link
  SELECT id, embedding <=> :target AS dist
  FROM tropes WHERE embedding IS NOT NULL AND status = 'approved'
)
SELECT wt.work_id,
       min(d.dist * (2.0 - wt.relevance_score))
         * CASE WHEN wt.work_id = ANY(:wanted_ids) THEN :genre_factor ELSE 1.0 END AS score,
       coalesce(
         min(d.dist * (2.0 - wt.relevance_score)) FILTER (WHERE wt.trope_id = ANY(:nearest_20)),
         min(d.dist * (2.0 - wt.relevance_score))) AS raw_score
FROM work_tropes wt JOIN d ON d.id = wt.trope_id
WHERE (wt.trope_id = ANY(:nearest_20) OR wt.work_id = ANY(:wanted_ids))
  AND wt.work_id <> ALL(:held_back)
GROUP BY wt.work_id
ORDER BY score, wt.work_id
LIMIT :pool_limit
```

**Two scores.** `score` orders. Exclusions are judged on a score without the factor, because
`_apply_exclusions` drops a book when `neg <= pos` [V `server.py:166-187`]: a lower positive score
would save a book. The rule: **a book that today's search drops for a stated exclusion is still
dropped when genres are used.**
- **A book that is a candidate in today's search** is judged on exactly the score today's search
  merges for it.
  - To know it, the search also runs today's trope statement (about 3.5 ms) and takes today's style
    cut from the style arm's own ranking.
  - Both use today's held-back set, without the recent reads. Otherwise the places those free would
    let more books into each cut, and a merged score could be lower than today's.
- **A book that is a candidate only because of the genres** is judged on `raw_score`: its best link
  among the 20 nearest tropes, or over all its tropes when it has none among them, merged with its
  unfactored style score if the style arm returned it. A book carrying the excluded trope itself
  (distance 0) is always dropped.
- **The best link over all tropes is not used for a book that has one among the 20,** because it can
  be lower than today's score.
- **How many books this concerns** [M `17`], over 200 made-up searches and 11 exclusions (Fantasy,
  Romance, War, Dark and others):

| Wanted genre | Reached works whose best link lies outside the 20 | Exclusions that hold today and "best over all tropes" would have lost |
|---|---|---|
| History | 176 of 2,772 (6.3%) | 79 of 2,136 (3.7%) |
| Fantasy | 3,527 of 43,799 (8.1%) | 2,810 of 63,109 (4.5%) |

  With the rule above, none are lost. For the `rare_kind` reader's targets and History, 16 of 41
  wanted works are reached today (3 with a better link outside the 20) and 25 are pulled in.

**The style arm.**
- A sibling of `rank_tagged_works` takes the wanted ids and returns `(id, raw, score)`: `raw` is
  today's distance, and `score` is `raw` times the factor for a wanted work. It sorts by
  `(score, not wanted, id)`, then cuts. It reads the rows with today's held-back set, takes
  today's cut for the exclusion rule above, and drops the recent reads before its own cut. `rank_tagged_works` itself is unchanged.
- A work that meets every requested style has distance 0, and 0 times the factor is 0. A wanted
  work can tie it, and then goes first, but never passes it.

**Merging and the final order.** `_merge_min` merges the ordering scores, the raw scores and today's
scores separately. `_apply_exclusions` decides drop, demote or keep on today's score where there is
one and on the raw score otherwise, then sorts each group by `(score, not wanted, id)`. Without
genres it sorts by `(score, id)`, as today [V `server.py:177`].

**One held-back set for both arms.** With genres matched, it is today's set (To Read, dismissed,
recently pitched) plus the books the reader finished too recently to re-read.
- Both arms already take such a set as `exclude_work_ids`, so a search with genres and styles and no
  tropes is covered too.
- "Too recently" is `not reread_eligibility(latest completion)[0]`, the one rule in
  `pitches/service.py:253`, applied to each work's latest read as `get_read_status` does
  [V `server.py:675-692`]. There is no second constant.
- Why: with the factor alone, five of the top ten are the reader's own recent reads, which are then
  dropped after the cut (S1 above).
- **(call)** Only when genres matched, so other searches are unchanged. Doing it for every search
  would be a small change of its own.

**The factor** is 0.8, one constant, `GENRE_FACTOR` **(call)**. With 0.9, 5 of the top ten were
history; with 0.8, 8; with 0.7, all 10. 0.8 leaves room for books of other kinds that fit the tropes
best, which is what "move only" is for.

**Edge cases.**
- **Matching.** Asked genres and stored tags are compared folded: lower case, ASCII letters and
  digits only. The Python fold and the SQL fold agree on all 505 stored tags [M `20`].
- **An empty key.** A genre written in a non-Latin script folds to nothing. Empty keys are dropped
  before the pre-query and reported as unknown; otherwise all such tags would match each other. No
  stored tag folds to nothing today [M `20`].
- **Unknown** means the key is empty or matches no tag on any work. The list shown to the Analyst is
  guidance, not the matching set: a genre the reader names matches if any work carries it.
- **No genre given, or none known:** today's statements, byte for byte.
- **Genres with styles and no tropes:** the style arm alone.
- **Genres with neither:** `[]`, as today. Genres move books; they do not form a search.

**Latency** (execution time on the template, median of six runs, range in brackets; without the
unchanged nearest-tropes query) [M `18`]:

| Wanted genres | Pre-query | Statement as specified | The same with the distance written inline |
|---|---|---|---|
| none (today's statement) | | 3.5 ms (3 to 12) | |
| History: 59 works, 459 links | 9 ms (7 to 16) | 12 ms (10 to 20) | 12 ms (9 to 22) |
| Fantasy: 576 works, 5,406 links | 9 ms (7 to 14) | 16 ms (14 to 21) | 38 ms (33 to 53) |
| Fantasy, Adventure and Romance: 703 works, 6,331 links | 9 ms (8 to 19) | 16 ms (15 to 25) | 45 ms (40 to 65) |

Both forms returned the same 30 rows with identical scores in all three cases. With today's
statement run beside it, a genre search adds roughly 20 to 30 ms, and a common genre costs little
more than a rare one.

### What the search returns

- **`search_internal_database`** still returns a list, which the eval reads as `{"result": [...]}`.
  When genres matched, each row gains `in_wanted_genres`. Unknown genres have no place in a list:
  they are logged as a count, so the Critic's direct search does not learn of them.
- **`get_recommendation_candidates`** gains `unknown_genres` at the top level, only when there are
  any. `curate_candidates` gains `target_genres` and passes it on. `_candidate_view` copies
  `in_wanted_genres` when the row has it.
- **The one-shot pipeline** [V `agents/pipeline.py`]. Its first step (`extract_candidate_ids`)
  ignores genres, so that search is today's. Its Analyst and Critic are the web chat's own classes,
  so with the switch on they get the variants, and the Critic's own searches can carry genres. The
  eval does not measure this path.

### Who supplies the genres (settled, question 5)

- **The Analyst** answers with `TargetsWithGenres`: `Targets` plus `genres`. There is no field for
  genres to avoid (question 4).
- **The reader profile.** Its genre entries are ranked by `rank_items` with no catalog comparison
  and carry `liked` and `rated_low`. **(call)** Under the switch the list holds 8 genres instead of
  6, which brings Nonfiction in (Biography, ninth, stays out), and the size cap is 2,700 characters
  instead of 2,400.
  - Measured with `build_profile` on seven made-up readers [M `19`]: with 8 rated genres the
    profiles are 2,565 to 2,675 characters, so all 15 tropes stay at 2,700. At 2,400, two to four
    tropes would be dropped.
- **The Librarian** copies the Analyst's genres into its search and may add genres the reader names.
  **The Critic** passes on the genres it is handed. So genres must survive one prose copy, or two
  for the Critic. A lost genre gives today's search, never a worse one, and the eval counts how
  often each agent's searches carry genres.
- The exact wording is in Appendix A.

### The closed genre list

- **What it holds.** Folded keys on five or more works, each in its commonest spelling, minus five
  umbrella and audience tags that sit on every kind of book: Fiction, Young Adult, Adult, Juvenile
  Fiction and Juvenile Nonfiction **(call)**. That is 71 names today [M `15`].
- **Where it lives.** A new module, `agents/genre_list.py`, with its own process cache.
  - `ApprovedVocabularyCache` cannot hold it as it stands: its `_load` checks for approved style
    tags and logs their number [V `agents/style_tags.py:222-255`]. The class becomes a generic cache
    whose check and log wording are constructor arguments. The style-tag cache keeps its name,
    behaviour and tests **(call)**.
  - **The seed**, used when the database has not answered, is a constant in the same module: the 71
    names above.
  - **It loads only with the switch on**, at the places that warm the style tags for the ADK agents:
    `api/main.py:123` (start-up), `agents/runtime.py:135` (web chat) and `agents/backends/adk.py:28`
    (one-shot).
  - **The eval** must not fall back to the seed unnoticed. `genre_list.load_strict()` is called
    beside `style_tags.load_strict()` [V `evals/runner.py:139`], and the suite reads the same list
    from the template when it records the prompts [V `evals/suite.py:290-307`].
- **Consequence.** The Analyst's rendered instruction depends on the catalog, as it already does on
  the style vocabulary. In the eval the template is fixed, so the text is too. The pinned test
  renders from the seed.

### Is leaving the tags as they are enough? (question 2, tentative)

Yes, for this purpose. The wanted kind goes from 1 to 8 of the top ten. What goes wrong is wrong tags
on single books: 3 of the 8 also carry a science fiction or fantasy tag, and one of those, *The Sea
Hunters II*, is non-fiction. A map from tags to kinds would carry those errors through unchanged, and
folding already solves spelling. If the first look shows the Analyst choosing tags badly, a map comes
back to the owner with the eval's numbers.

### How the switch keeps production unchanged

The pattern is `CHAT_READER_PROFILE`'s: the variant is chosen when the agents are built.

| What | Off (unchanged) | On |
|---|---|---|
| `search_internal_database`, `get_recommendation_candidates` | today's functions | two functions with `target_genres`, whose `__name__` is the original name so the model sees the same tool; not registered with FastMCP |
| `get_reader_profile` | today's function | a variant with rated genres and a true docstring, same name |
| Analyst answer shape | `Targets` | `TargetsWithGenres` |
| Instructions | `analyst_profile.md`, `librarian.md`, `critic.md` | new files `analyst_profile_genres.md`, `librarian_genres.md`, `critic_genres.md` |
| Tool registry | `agent_tools(reader_profile=...)` | `agent_tools(..., genre_search=...)` returns the variants for the Librarian, the Critic and the Analyst (`get_reader_profile`) |
| Claude backend | its own instructions and hand-written schemas | the same: it ignores the switch, as it ignores `CHAT_READER_PROFILE` [V `agents/backends/claude.py:79`, `:142`; `claude_tools.py:46-93`] |

**Proof that off means unchanged.** These pass without being edited:
- both pinned declaration files and their tests [V `test/unit/test_adk_mesh_declarations.py`];
- every existing hash in `prompt_files/manifest.json`;
- the registry's drift test (which compares with ADK only) and the Claude schemas file.

Two new tests add that with no genres the compiled SQL is today's, and that with the switch off the
profile is today's for a fixture reader.

**What the build must touch besides:**
- `_MESH_SWITCHES` gains the setting, and `adk_mesh_declarations_genre_search.json` pins the
  Librarian, Analyst and Critic with the switch on.
- `chat_prompt_versions` lists the three new prompts and takes the genre list as it takes the
  vocabulary [V `agents/prompts.py:148-172`].
- `test_known_tool_names_match_the_mesh_building_code` reads the identifiers passed to
  `make_async_tool` in the source [V `test/unit/test_evals_cases.py:358-386`], so it must map each
  variant to its public name.
- A test that each new prompt file equals its original apart from the changes in Appendix A, so the
  copies cannot drift.

**Later switches multiply the variants.** The series Librarian slice (#300) changes the same
`Targets` class, `get_work_details`, `curate_candidates`, `critic.md` and pinned files
[V `2026-12-23-series-and-position-design.md:1150-1182`]; slice 2 also changes the Critic's prompt
and the candidate rows. Rule **(call)**: an adopted switch is folded into the default before the next
one touches the same file; until then a later switch requires the earlier one, in code.

### As built (PR #336, after its reviews)

Three points of slice 1 differ from the text above. ADR-112 describes the result.

1. **Matching.** Folding alone is not enough. The cleaner stores the spellings its maps hold as
   another genre ("historical fiction" as "Historical"), and 39 of those 51 could never match. An
   asked genre is now looked for under its own key and under what the maps store for that spelling.
   The cleaner's other guesses are not applied: they would read "Fiction without romance" as Romance.
   - **The split rule.** An entry with commas or slashes is split. Each part is looked for the same way,
     and also under the whole entry. A part that finds nothing is named as unknown.
   - Fiction, Young Adult, Adult, Juvenile Fiction and Juvenile Nonfiction are looked for only when they
     are all an entry says, or all the maps store for it. In "Fiction, Historical" the Fiction is
     passed over, and is not called unknown.
   - Lists in lists and JSON texts are read as the list they stand for. At most 20 genres are read,
     before the session opens.
2. **Exclusions: the fill rule.** An exclusion can fall on every book the genres brought in. In the
   review's case, 35 wanted books that all carry the excluded trope filled the pool of 30 and were
   dropped, and nothing was left where today's search returns ten books.
   - The survivors of the pool with genres now come first. Only where they are fewer than `limit` do
     today's surviving books, less the recent reads, fill the places left, best first.
   - So a wanted book that is a near miss of the exclusion keeps its place beside books clear of it.
     The final order is unchanged: clean books before near misses, then by score.
   - "One limit behind exclusions" under "Residual risks" no longer holds as written. The result can
     still be shorter than `limit`, but never shorter than today's, recent reads aside.
3. **The closed list.** It holds at most 100 names, the genres on the most works, still written in name
   order. A name is letters, digits, spaces and & ' - / . in at most five words and 60 characters,
   because the tags come from outside sources and the list goes into an instruction. All 71 names
   of the seed remain.

### As built: the eval's side (ADR-113)

Three points of "How it is measured" below differ. No run has been made.

1. **`must_have_genres` asks for most of the picks, not for one,** and a pick with an unwanted genre
   does not count. With the reader profile on and no genre search, one pick of the kind is there in 6
   of 9 recorded repeats of the three cases, and most picks are in 3. A second scorer counts the
   share.
2. **Three more cases from the same reader.** The row of the three alone would have had no interval:
   a comparison gives none under five paired cases. The estimate is $8.95 a side, $17.89 for both.
3. **It came after slice 1, not before.**

Replaying recorded searches on the template also showed two limits this design does not name.
ADR-113 has the numbers.
- "0 times the factor is 0" (under "The style arm") means that in a search that also names styles no
  wanted book passes one that carries them all. A kind that is rare among those books stays out.
- A liked genre can lift books of a kind the reader rated low, when they carry both.

## Slice 2: the Critic judges fit to the reader

### The division of roles

| Stage | Its job | Where it lives |
|---|---|---|
| Analyst | Says what to look for, broadly; may add a stretch; never excludes a genre **(owner, 2026-12-26)** | model |
| Search | Supplies candidates; genres move books and remove none | code |
| Critic, or the Librarian when it ranks alone | Judges each candidate for this reader; may rank lower or set aside, with a reason; may keep a stated exception **(owner, 2026-12-26: "the Critic might though")** | model, reading data on each candidate |
| Presenting tool | Hard rules only | code |

### What each candidate carries

With `CHAT_READER_AWARE_CRITIC` on, each candidate gains `reader_record`: names and counts only.
- `genres`, `tropes` and `styles`: for each of the candidate's own that the reader has read,
  `{name, books, liked, rated_low}` by ADR-103's baseline rule.
- `basis`: `ratings`, `reads_only` or `thin`, so a thin record is read as weak.
- The reader's books are read once per tool call, whatever the number of candidates, by the
  profile's own `load_inputs` (five statements plus the style read
  [V `reader_profile/reads.py:97-122`]). Candidates are then looked up in memory.
- `get_work_details` gains the same block, because the Critic can search directly.

### What the Critic may do, and how it is recorded

- It may set a book aside only on the reader's record, by the profile's own threshold: `rated_low`
  above `liked`, and about half the books or more [V `analyst_profile.md:24-27`]. Never on one
  rating.
- **In prose** (the web chat today) it ends with one line per such book:
  `Set aside: <title> - <reason>`.
- **In JSON** (`CHAT_CRITIC_VERDICT`, and the one-shot pipeline) it fills
  `set_aside: [{work_id, reason}]`. `CriticVerdict` and `critic_verdict.md` are used with the switch
  off too, so both need variants: `CriticVerdictWithSetAside` and a new prompt file. The existing
  prompt is pinned by the manifest, but nothing pins the `CriticVerdict` schema: slice 2 first pins
  it as it is.
- The Librarian gets the same rule for when it ranks alone.
- When everything is set aside, the Critic says so and the Librarian goes to the Explorer, as it
  already does for poor candidates [V `librarian.md:36-38`].

### What the presenting tool still enforces in code

Its refusals stay: the title check (ADR-073), `cooldown`, `dismissed`, `already_read`, and series
order when #300's Librarian slice lands. Constraints the reader stated join them if PR #269 is built
to do so. **Ratings are never a refusal there**: the book may be a stated exception, or one the
reader asked for.

### Why both slices

A reader-aware Critic can turn down a bad pick but cannot create a good one: today's top ten holds
one history book. Genre search fixes the supply. Then 3 of the top ten still carry a science fiction
or fantasy tag, and the Critic is the check on those.

### As built: slice 2 (PR #343)

Six points differ from the text above. ADR-115 describes the result and holds the measurements. No model
has run with it.

1. **The record is sorted.** `genres`, `tropes` and `styles` each hold two lists, `rated_low` and
   `liked`, of the entries described above. The model compares two lists instead of two numbers for
   every entry.
2. **Only clear entries are listed,** by the profile's threshold, applied in code: on five books or more,
   more on one side than on the other, two in five or more there. The rest would not decide a judgment.
3. **A dislike also needs a low average,** half a star or more under the reader's baseline. Without that,
   a reader who gives mostly threes and fours has their own main kind held against most of what they
   would read next: the baseline is their own average, so whatever they read most has many books under
   it. The threshold above has this hole wherever it is used to rule something out.
4. **Genres alone decide, and a mixed record has a rule.** A book is set aside when one of its rated-low
   genres has no liked book at all, or when it has more rated-low genres than liked ones. The threshold
   on any genre would set aside 83 of 200 books of the kinds three made-up readers like; this sets
   aside 2, and 76 of 80 of the kinds they rated low. Tropes and styles only order.
5. **A record that does not rest on ratings lists nothing,** so a thin record cannot be used against a
   book. The design asked for it to be read as weak.
6. **`load_inputs` is called without its two catalog counts,** which the record does not use.

## Goals

1. A search can name wanted genres; those books move up and are pulled into the pool, and no book is
   removed for its genres.
2. The `rare_kind` reader's open request returns history, measured by the eval.
3. With the switch off, nothing changes.
4. A book that today's search drops for a stated exclusion is still dropped when genres are used.
5. The ranker sees how this reader rated each candidate's genres, tropes and style, and gives a
   reason for every book it sets aside (slice 2).
6. Each slice is measured on its own.

## Non-goals

A per-work fiction/non-fiction fact; canonical kinds; a work-level embedding; cleaning the genre
tags; genres to avoid as a search argument; the fallback rows; the Claude backend.

## Constraints

- The owner's answers above.
- A low-rated kind never becomes a search exclusion the reader did not ask for
  [V branch `evals/scorers.py:743-801`].
- A rule that must hold lives in code, not prose (ADR-073).
- No database session is open during a network call (ADR-059).
- No new dependency, no migration.

## Testing

TDD, with assertions on every promised side effect (`docs/testing_strategy.md`, `CLAUDE.md`).

**Slice 1, unit:**
- The fold: "Fantasyromance" matches "Fantasy Romance"; empty keys are dropped and reported; blank,
  non-text and string-for-list inputs are handled.
- The compiled statement holds the CTE, the `FILTER`, the `coalesce` and the held-back set before
  the `LIMIT`. With no genre known, both arms' SQL is today's.
- Merging and ordering, on plain score maps: today's score decides exclusions where there is one, and
  the raw score otherwise; on a tie the wanted book is first after the final sort as well as inside the style arm.
- The held-back set follows `reread_eligibility` at its boundary and reaches both arms.
- The profile under the switch: for the `rare_kind` reader the genres are History, Adventure, War,
  Fantasy, Science Fiction, Space, Nonfiction, Young Adult, and all 15 tropes stay.
- `in_wanted_genres` and `unknown_genres` appear only when they should.
- The genre list loads only with the switch on; the seed is used on failure; the strict load raises.
- The proofs under "How the switch keeps production unchanged".

**Slice 1, `db_integration` (CI),** because Postgres computes the scores:
- **"Move only":** every work outside the wanted genres has exactly the score it has in the same
  search without genres.
- **Exclusions:** a wanted book that today's search drops for a stated exclusion is still dropped.
  Three fixtures:
  - a link at distance 0.10 with relevance 0.2 (0.18 today), another trope outside the 20 at 0.15
    with relevance 1.0, and an exclusion at 0.16;
  - tropes and styles together: a style candidate only today (0.60), whose raw trope score is 0.30
    once genres pull it in, and an exclusion at 0.33;
  - a trope candidate today that makes the style cut only because recent reads are held back, with
    the better style score.
- A wanted book outside the 20 nearest tropes enters the pool, and is dropped when it carries the
  excluded trope.
- An unwanted book that still scores better ranks above a wanted one.
- Held-back and recently read books never appear, also with styles and no tropes.
- The Python fold and the SQL fold agree, non-Latin and accented tags included.

**Slice 2, unit:** `load_inputs` is called once per tool call, for one candidate and for ten;
`set_aside` parses with defaults; the prose line is fixed by the instruction; with the switch off,
the `CriticVerdict` schema and its prompt are unchanged.

## How it is measured

- **The target:** the three `rare_kind` cases, expected to fail today on both sides
  [R ADR-108; V branch `evals/cases/generic.toml:289-309`, `:454-473`].
- **An eval PR comes before slice 1,** based on `main` after PR #324 merges, because the cases and
  scorers it edits exist only there. It changes the case-set hash. It adds:
  - `must_have_genres`, a picks check that at least one pick is of the wanted kind (`history`,
    `biograph`, `nonfiction`), as its own scorer with direction `HIGHER`;
  - `genres_to_search`, the share of searches carrying genres, separately for the Librarian and the
    Critic, and the share of candidates with `in_wanted_genres`; both with direction `None`, because
    they count what happened;
  - `CHAT_GENRE_SEARCH` in `CHAT_SWITCHES` and `AMBIENT_SETTINGS` [V branch `evals/config.py:53-61`],
    and the refusal of genre search on with the profile off;
  - a configuration `genre-search.toml`: `reader-profile.toml` plus the switch;
  - in the free preflight, the reader's rated genres and the closed list.
- **What switches it on:** question 6.
- **Cost:** question 10, settled.

## Order of work

| In flight | How it relates |
|---|---|
| #258 reader-profile comparison (PR #324, open; the comparison is under way) | **Comes first.** Slice 1 depends on the profile. It can be built meanwhile, and merges after the comparison. |
| #182 / PR #269 conversation state (not approved) | It does not change the search's arguments. Inside the same function it reads a stored list from a context variable, and `get_recommendation_candidates` gains `applied_exclusions` [V branch, design lines 234-261]. If both land, stored exclusions are judged by the same rule. |
| #189 / #190 provider-neutral backend | Shares the tool registry. Parallel. |
| #300, the series Librarian slice (designed) | The same schema, tool, prompt and pinned files: see "Later switches multiply the variants". Neither comparison includes the other's switch. |

No other planned slice changes the ranking statement [I from both designs].

## Slices and rollout

1. **Slice 1: genre search**, behind `CHAT_GENRE_SEARCH`, after its eval PR.
2. **Slice 2: the reader-aware Critic**, behind `CHAT_READER_AWARE_CRITIC`.
3. **Later, each its own design if wanted:** a map of tags to kinds; a scout-decided
   fiction/non-fiction fact; cleaning the genre tags; pruning the 459 fallback links; holding back
   recent reads in every search; a work-level embedding.

Each slice: build with the switch off, CI, the free first look, the paired comparison, the
owner's reading of it, then a separate go-ahead to switch it on in production.

## Residual risks

- **A book of the wrong kind can still be picked** when too few of the right kind score well. Slice 2
  is the check.
- **Tag noise.** About half of the History works are novels, so a `rare_kind` case can fail on a
  good pool.
- **An accepted oddity of the exclusion rule.** A book that is a candidate today can be dropped on
  today's score, while a similar book that is a candidate only because of the genres is judged on its
  raw score and kept.
- **One limit behind exclusions.** A stated exclusion can leave fewer than `limit`, as today.
- **The factor is untuned**, and the measured targets stand in for the Analyst's own words. The
  first look is the check on both.
- **One made-up reader, three cases; and production may differ from the 2026-12-15 template.**

## Appendix A: the new wording (slice 1) **(call)**

**Argument `target_genres`**, in the docstring of both search tools: "target_genres: kinds of book
the reader wants, as genre tags ("History"). Books carrying one move up; nothing is removed, and
genres alone do not search. in_wanted_genres on a result says whether it carries one." In
`get_recommendation_candidates` also: "unknown_genres lists genres no book carries."

**Field `genres`** of `TargetsWithGenres`: "Kinds of book the user wants, as exact genre tags from
the list. Never a genre to avoid."

**`get_reader_profile` docstring**, the genres line: "genres: the genres they read, each with books,
liked and rated_low as for tropes. A genre read often can stand high although it was rated low: read
the counts."

**`analyst_profile_genres.md`**, against `analyst_profile.md`:
- Line 30 becomes: "- genres is counted like tropes. A genre the reader reads often can stand high
  although they rated it low, so go by the counts: more liked than rated_low is a kind they enjoy."
- Line 35 becomes: "Respond with the structured fields tropes, styles, genres, session_constraints."
- Added at the end:

```text
GENRES: in genres, name the kinds of book to look for, at most three, as exact tags from the
list below. When the request names a kind ("a history book"), use that; if it is not on the
list, write it in the user's words. When the request leaves the kind open, choose from the
profile's genres with more liked than rated_low. If neither points to a kind, leave genres
empty. Genres move matching books up and exclude nothing: never put a kind to avoid there.
Genre tags:
{genre_tags}
```

**`librarian_genres.md`**, against `librarian.md`:
- Step 1: "structured trope/style targets" becomes "structured trope/style/genre targets".
- Step 2 gains: "Pass the {analyst}'s genres as target_genres, and any kind of book the user names.
  They move matching books up and exclude nothing."
- Step 3: "Give the {critic} the session constraints too" becomes "Give the {critic} the target
  genres and the session constraints too".

**`critic_genres.md`**, against `critic.md`, step 1:
- "with the target tropes and styles" becomes "with the target tropes, styles and genres
  (target_genres, also on 'search_internal_database')".
- Added: "in_wanted_genres marks a book of a kind the reader wants; a book without it is not
  disqualified."

## Appendix B: the measurement files

In the author's scratch folder `design-334/` (not committed). All ran on `eval_base_20261215`,
read-only.

| File | What it measures |
|---|---|
| `01` to `06` | genre tags, the tail, kinds and overlaps, History and Nonfiction works, fallback rows |
| `07`, `12` | the `rare_kind` reader's genres by count, and under `rank_items` |
| `08` to `10` | the trope arm today and narrowed; History ranks by pool size |
| `13` | the top ten with the reader's own books in |
| `15` | the folded closed list |
| `17` | the raw score's definition and stated exclusions |
| `18` | timing of the specified statement and its inline form, and that their rows are equal |
| `19` | profile sizes for seven made-up readers |
| `20` | the Python and SQL folds compared |
