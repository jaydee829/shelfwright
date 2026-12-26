# Genres in the candidate search, and the Critic's part in fit to the reader (GH #334)

Design. Status: draft for owner approval (2026-12-26), revised the same day after the owner
answered four of its questions. Nothing is built, and nothing here changes the app, its data or
its prompts. Items marked **(owner, 2026-12-26)** are the owner's answers, relayed by the
coordinator, and are not reopened. Items marked **(owner)** are his earlier words on issue #334.
Items marked **(call)** are the author's choices; correct any of them.

Evidence markers:
- **[V `path:line`]** read in the code at that place on `origin/main` (c0f44c3), or on a named
  branch: `feat/258-eval-reader-profile` (5f94d53, draft PR #324), `feat/300-series-order`
  (PR #333), `docs/182-conversation-state-design` (PR #269).
- **[M `file`]** measured by the author on 2026-12-26 on the local eval template database
  `eval_base_20261215` (a copy of the production catalog taken on 2026-12-15). Every query was
  read-only (`default_transaction_read_only=on`) and used catalog tables only (`works`,
  `work_tropes`, `tropes`, `work_style_tags`). No reader table was read, and no model or embedding
  call was made: where a search needed a target vector, the stored embeddings of existing tropes
  were used. The SQL, the scripts and their outputs are in the author's scratch folder
  `design-334/`, listed in the appendix. Production was not measured.
- **[R]** read in a posted result or note (an issue, a PR body, an ADR), named there.
- **[I]** the author's inference, not checked by running anything. **[A]** assumed or
  remembered, not checked.

What was run: the read-only catalog queries above, timing of two search statements with `EXPLAIN
ANALYZE`, and three Python scripts that read the query output with the repo's own pure functions
(`etl/trope_predicate.is_fallback_trope_name`, `reader_profile/ranking.genre_counts`). Not run: any
test, any model call, any embedding request, any request to Hardcover, Google Books or Open
Library, any eval run, anything against production.

Words used here:
- A **work** is one book as the catalog knows it. Its **genres** are the text tags stored in
  `works.genres`, cleaned on the way in by `etl/tag_cleaning.clean_genres`.
- A **kind** is what a reader means by "a history book" or "science fiction": a reader's word,
  not a stored tag.
- A **trope** is a narrative pattern linked to a work (`work_tropes`), with an embedding.
  A **fallback trope** is a genre or mood stored as a trope row because the work had no real
  tropes when it was saved (`etl/persist.py`).
- The **Librarian** is the chat agent the reader talks to. The **Analyst** turns the request into
  search targets. The **Critic** ranks candidates. The **Explorer** searches the web.
- The **candidate search** is `search_internal_database`; the tool the Librarian and the Critic
  call, `get_recommendation_candidates`, wraps it. The **pool** is the set of works the search
  ranks before it cuts the list to the number asked for.
- The **reader profile** is what `get_reader_profile` gives the Analyst when the switch
  `CHAT_READER_PROFILE` is on (ADR-103, off in production).
- The **eval** is the Librarian eval suite (ADR-095, ADR-106, ADR-108): scripted conversations
  with made-up readers, scored by code and by a judge. The **`rare_kind` reader** is the made-up
  `book_club_rare_kind`, added on PR #324: 28 science fiction and fantasy novels, 24 rated one or
  two stars, and 20 narrative history books, 19 rated four or five. Its three cases are tagged
  `rare_kind` and are expected to fail today.

## Questions for the owner

### Settled (2026-12-26)

1. **Do wanted genres restrict the pool, or only move matching books up?** Owner: "Move only".
   **(owner, 2026-12-26)** Genres re-rank; they never remove a book from the candidates. The
   catch, measured below: today's pool is cut before any ranking could use genres, and for the
   `rare_kind` reader it holds one history book. So the genre signal must enter the score that
   forms the pool, not a re-ordering after it. See "Where the genre signal enters".
2. **The stored genre tags as they are, or a small set of kinds?** Owner: "I think we can leave it
   be for the Analyst?" **(owner, 2026-12-26; tentative)** No canonical kinds in this slice: the
   Analyst names genres as the catalog stores them. The numbers support it for re-ranking: tags as
   stored pull the wanted kind into the top ten (7 of 10 for the `rare_kind` reader, from 1 today).
   The noise that remains is wrong tags on single works (a history book tagged Science Fiction, a
   novel tagged History), which a map of tag spellings to kinds would not cure. So the author does
   not put the mapping back to him as a question; see "Is leaving the tags as they are enough?".
3. **Is fiction versus non-fiction a first cut of its own?** Owner: "No, it just highlights
   something the critic should catch and should change the ordering." **(owner, 2026-12-26)** No
   separate cut. It is ordering, and the Critic's judgement.
4. **Is a genre ever avoided when the reader has not asked?** Owner: "Not intentionally by the
   Analyst, only through reranking, the Critic might though." **(owner, 2026-12-26)** The Analyst
   never excludes a genre; ordering may push a genre down; the reader-aware Critic may drop a book,
   with a reason. See "Slice 2: the Critic judges fit to the reader".

### Still open

Each has the recommended answer and the alternative. A reply such as "1 yes, 2 yes, 3 yes, 4 yes"
accepts them all.

1. **Who supplies the genres?**
   **Recommended: the Analyst, in a new `genres` field of its answer; the Librarian may also pass
   genres the reader names ("a history book") directly.** For the `rare_kind` reader, who names no
   kind, only the Analyst can supply them, from the reader profile. That needs the profile's genre
   list to carry the same `liked` and `rated_low` counts its tropes carry: today it is a plain
   count, and History comes fourth, behind Fantasy, Science Fiction and Adventure, with nothing to
   say it is the kind this reader likes [M `07`; V `reader_profile/ranking.py:393-397`]. The
   Librarian copies the Analyst's genres into its search call as it copies tropes today; a dropped
   genre falls back to today's search, never to something worse, and the eval counts how often it
   happens. *Alternative:* the search tool reads the Analyst's answer from the turn's state in
   code, with no copy by the Librarian. Better, but it depends on where conversation state ends up
   (#182, PR #269) and on the provider-neutral backend (#189), so it is left to them.

2. **How is it measured, and what switches it on?**
   **Recommended: a new switch, `CHAT_GENRE_SEARCH`, off by default, measured as reader profile on
   plus genre search on against reader profile on alone, on one revision.** It is switched on when
   the three `rare_kind` cases go from failing to passing in most repeats, the `rated_low` cases
   are not worse, and no other code scorer is worse beyond the noise the paired comparison reports
   (ADR-106). By the suite's own estimate that is about $8.51 a side; at the first baseline's
   measured cost per step it is nearer $3.76 a side (76 steps, 3 repeats, $0.0165 a step)
   [R PR #324]. A free first look at the three `rare_kind` cases comes first. *Alternative:*
   compare genre search against today's production configuration (profile off), which mixes two
   changes.

3. **The order of the two changes: genre search first, the reader-aware Critic second?**
   **Recommended: yes, one after the other, each behind its own switch.** The measured failure is
   supply: the pool holds one history book, and no judgement after the search can create a good
   pick from it. With genre search on, three of the top ten for the `rare_kind` reader are still
   tagged science fiction or fantasy [M `10`], and that is the Critic's job. *Alternative:* one
   slice with two switches, measured as four combinations (about twice the eval cost); or the
   Critic first.

4. **Do the genre-as-trope fallback rows stay?**
   **Recommended: yes; leave them for their own cleanup.** In the template no work depends on
   fallback rows alone: all 1,186 works have at least one real trope [M `04`]. What remains is 459
   fallback links on 133 works that also have real tropes [M `06`]; the existing prune
   (`scripts/clean_catalog.py --prune-fallbacks`, ADR-052) is the tool for those, after a
   read-only count on production. Genre search does not need them gone. *Alternative:* remove the
   fallback writer in `etl/persist.py` in the same slice, so new works never get such rows.

## Intent and why

A reader who wants a history book should be offered history. Today the catalog search cannot be
asked for a kind of book: it matches the tropes and styles the Analyst writes, and a trope that
history books carry is carried by many novels too. So the common kind comes back whatever is asked
for. The owner: "Adding in genres would narrow things." and "Maybe we need to add in the genre
piece now as opposed to later?" **(owner)** He also named the structural problem behind it: "tropes
go into non fiction works and that isn't really the right structure but I've let it go because
it's still somewhat informative." **(owner)**

His question about the Critic widens the design: "What is the Critics role in this? Shouldn't it be
looking at suggestion from the Analyst and saying 'they don't like fantasy, don't suggest that'?
Whereas the Analyst is much more open, allowing the discovery of new things the reader might not
know they like?" **(owner)** His four answers settle the division: the Analyst is open and never
excludes; genres move books, never remove them; the Critic catches the wrong kind and may drop it,
with a reason.

## Today, traced through the code

### The candidate search

- `search_internal_database(target_tropes, target_styles, limit, exclude_tropes,
  exclude_styles)` [V `src/agentic_librarian/mcp/server.py:231-238`]. There is no genre argument.
- **Trope arm.** The target texts are embedded and averaged; the 20 approved, embedded tropes
  nearest that average are found (`_POOL_NEAREST_TAGS = 20`); works linked to them are scored by
  their best link (cosine distance times a penalty for low link relevance) and the best `limit x 3`
  are kept (`_POOL_OVERFETCH = 3`) [V `server.py:122-123`, `:128-142`, `:267-281`]. A work linked
  to none of the 20 tropes cannot enter the pool, however good a fit it is.
- **Style arm.** Requested styles are mapped to vocabulary tags and tagged works are ranked by how
  many they carry; its best `limit x 3` are merged with the trope arm's, keeping each work's best
  score [V `server.py:283-291`, `:156-163`; `style_vocab/reads.py:413-445`].
- **Exclusions.** Each negative target is embedded and every candidate's best distance to it is
  measured; a candidate at least as close to a negative as to the positives is dropped, a near
  miss is ranked last [V `server.py:166-187`, `:296-311`].
- **The cut.** The merged pool, ordered by score, is cut to `limit` [V `server.py:311`]. Held-back
  books (To Read, dismissed, pitched recently) are removed inside the ranking statements, before
  their limits [V `server.py:261-265`, `:140-141`].
- **Output.** `genres` is returned for display with each candidate and read nowhere in the
  ranking [V `server.py:327-338`].
- `works.genres` is a text array with no index [V `db/models.py:105`;
  `alembic/versions/6c2cdc370222_baseline_pre_multi_user_schema.py:63`]. Works have no embedding.

### Who calls it with what

- The Analyst answers in a fixed shape, `Targets`: `tropes`, `styles`, `session_constraints`
  [V `agents/schemas.py:8-15`]; its answer goes to the Librarian as an agent tool result
  [V `agents/services.py:166-188`, `:320-323`].
- The Librarian is told to call the Analyst and then `get_recommendation_candidates` "with the
  targets" [V `agents/prompt_files/librarian.md:28-33`]. So the targets reach the search only
  through the Librarian's copy of them; no code joins the two. Only the one-shot pipeline wires the
  Analyst's answer into the search in code [V `agents/candidates.py:42-65`].
- The candidate tool adds read status and drops books read in the last two years
  [V `agents/candidates.py:80-133`].
- The tool registry lists each agent's tools for other backends and reads their signatures
  [V `agents/tool_registry.py:1-16`, `:99`, `:115`]; the Claude backend builds its own tool
  definitions from the same functions [V `agents/backends/claude_tools.py:80-92`]. A new argument
  reaches both through the function's signature and docstring [I].

### Genres in the reader profile

With `CHAT_READER_PROFILE` on, the Analyst reads one profile: up to 15 tropes with `books`,
`liked` and `rated_low` counts, up to 6 genres with a book count only, and style tags
[V `reader_profile/ranking.py:370-422`]. Its instruction says "genres says what the reader reads
most, not what they liked" [V `agents/prompt_files/analyst_profile.md:30`]. The rated-low rule is
in the same instruction: do not choose a low-rated entry as a target, and "Do NOT add a low-rated
entry to session_constraints" [V `analyst_profile.md:24-28`].

### The genre-as-trope fallback

When a work is saved with no real tropes, its cleaned genres and moods are written as trope rows
[V `etl/persist.py:642-675`]. Those rows are approved and embedded at once, so they take part in
the trope arm [V `scouts/trope_manager.py:95-119`]. The fast import pass opts out of writing them
(bugs.md 2026-06-23, PR #67), and a row is a fallback exactly when its cleaned name is part of the
work's own genres and moods [V `etl/trope_predicate.py:16-23`]. This is the only way a genre reaches
matching today.

### How genre tags are cleaned

`clean_genres` reduces a BISAC path to its deepest segment, maps known spellings to one form,
splits known combinations ("science fiction fantasy" becomes Science Fiction and Fantasy) and drops
"Fiction" when a more specific genre remains [V `etl/tag_cleaning.py:30-38`, `:81-89`;
`etl/tag_maps.py:52-65`, `:96-97`]. "historical fiction" becomes `Historical`, a different tag from
`History` [V `tag_maps.py:38`], and an unknown tag is kept in title case, which is why the long tail
exists [V `tag_cleaning.py:67`].

### The Critic today

- **Its instruction:** get candidates for the target tropes and styles, read details, check
  re-reads, "Rank candidates by similarity to Target Vibes", treat session constraints as hard
  filters, apply the series rule, justify each pick from its tropes, recommend three, or fewer if
  fewer are sound [V `agents/prompt_files/critic.md:5-34`].
- **Its tools:** `search_internal_database`, `get_work_details`, `check_reading_history`,
  `get_recommendation_candidates` [V `agents/services.py:244-249`]. `check_reading_history` gives
  the reader's rating of one named book [V `server.py:560-590`]; a re-read candidate carries the
  reader's rating of that book [V `agents/candidates.py:116-123`]. No tool gives the reader's record
  for a kind, a trope or a style, and the reader profile is held by the Analyst alone, and only
  with the switch on [V `agents/services.py:174-188`].
- **So:** the Critic judges how well a candidate fits the targets, not how well it fits the reader.
  The reader's low-rated kinds act only through the Analyst's choice of targets, and nothing after
  that checks a pick against them.
- **In the web chat the Critic is optional.** The Librarian holds `get_recommendation_candidates`
  itself and may rank and present without calling the Critic [V `services.py:320-330`;
  `librarian.md:30-35`].
- **What the first look showed** [R PR #324, ADR-108 residuals]: with the profile on, the Analyst
  chose the history books' tropes, and the picks still came back science fiction and fantasy in all
  three cases, with no stage objecting. Whether the Critic was called in those runs was not read
  for this design (the author did not read MLflow).

## What the catalog holds (measured)

All numbers are from the template [M], catalog of 1,186 works. Production may differ.

**Genre tags.**

| Measure | Value |
|---|---|
| Distinct genre tags | 505 (the same 505 when case is ignored) |
| Tags on exactly 1 work | 325 |
| Tags on 2 to 4 works | 103 |
| Tags on 5 to 19 works | 46 |
| Tags on 20 to 99 works | 21 |
| Tags on 100 or more works | 10, carrying 2,631 of the 4,546 tag uses |
| Tags on 5 or more works | 77, carrying 3,955 of the 4,546 tag uses (87%) |
| Works with no genre | 63 (5%) |
| Genres per work | 1 genre: 373 works; 2 to 9: 733; 10 or 11: 17 |

The ten largest: Fantasy 576, Adventure 418, Science Fiction 376, Young Adult 251, Fiction 241,
Thriller 198, Mystery 178, Romance 171, Dystopian 114, War 108. History is on 59 works, Historical
on 27, Nonfiction on 17, Biography on 14 [M `01`]. The tail is noise of every sort: places ("Boston
Mass"), cast ("Albinos And Albinism"), whole BISAC strings that escaped splitting ("Action Adventure
Epic Fantasy Fiction Horror Humorous"), reading-list labels ("To Read", "Bookclub"), and run-together
spellings of common tags (Fantasyromance 10, Youngadult 8, Enemiestolovers 7, Darkfantasy 3,
Highfantasy 3) [M `01`, `02`].

**The big kinds and how they overlap.** A work counts in every kind it matches; the patterns are the
author's and are listed in the script [M `04`].

| Kind (by tag pattern) | Works |
|---|---|
| Fantasy | 578 |
| Science fiction | 380 |
| Mystery, crime or thriller | 252 |
| Romance | 186 |
| A non-fiction family tag (nonfiction, biography, memoir, history, politics, science, philosophy, business and similar) | 104 |
| History | 59 |
| Science fiction or fantasy | 601 |

| Overlap | Works carrying both |
|---|---|
| Fantasy and science fiction | 357 |
| Fantasy and romance | 145 |
| Fantasy and mystery/crime/thriller | 106 |
| Science fiction and mystery/crime/thriller | 77 |
| Fantasy and history | 17 |
| History and mystery/crime/thriller | 13 |
| Science fiction and history | 10 |

Of the 376 works tagged exactly Science Fiction, 354 are also tagged Fantasy [M `06`]. That is the
eval's note that much science fiction is filed as Fantasy, in numbers.

**History.** 59 works are tagged History; 40 of them carry no science fiction or fantasy tag (the
issue's "about 48" used a wider definition) [M `04`]. Read by title, about half are narrative history
(*1776*, *Dead Wake*, *Bunker Hill*, *The Wright Brothers*) and the rest are novels the sources
tagged History (*Ancillary Justice*, *Outlander*, three Discworld novels, *Lessons in Chemistry*)
[M `05`; I by title]. 13 carry History and nothing else.

**Non-fiction.** 104 works carry a non-fiction family tag, but 83 of them also carry a tag that marks
fiction. 21 look non-fiction by their tags. All 21 carry real tropes, 7 on the median and 14 at most;
none relies on fallback rows [M `04`]. The tag Nonfiction cannot be trusted either way: of the 25
works tagged Nonfiction or Juvenile Nonfiction, 7 are novels (among them *A Dance with Dragons*,
*Reaper Man* and *Treasure Island*), and *The Hot Zone*, non-fiction, is tagged Science Fiction
[M `05`]. This is the owner's answer 3 in numbers: the split is ordering and judgement, not a cut.

**Fallback rows.** No work relies on fallback rows alone: every work has at least one real,
approved, embedded trope. 133 works carry fallback rows beside real ones: 459 links over 60 names,
262 of them a genre of the work and 197 a mood. The commonest: Romance 55, Dark 38, Fantasy 26,
Science Fiction 23, Adventurous 23 [M `04`, `06`]. Real searchable links: 9,399. Every work is
reachable by the trope arm, and 1,129 are style-tagged.

**The `rare_kind` reader's profile genres.** The made-up reader's 48 books all match catalog works by
title [M `07`, from the persona file on PR #324; no reader table read]. The profile's six genres as
built today, by count: Fantasy 28, Science Fiction 27, Adventure 26, History 21, War 20, Space 19.
With the reader's ratings counted (4 or 5 as liked, 1 or 2 as rated low, an approximation of
ADR-103's baseline rule): Fantasy liked 0 and rated low 24; Science Fiction 0 and 23; Adventure 3
and 20; History 19 and 1; Nonfiction 7 and 0 (eleventh by count, so not shown today).

## Why "move only" fails if it is applied after the pool (measured)

The targets: the five approved tropes most common on the `rare_kind` reader's liked history books
("The Brilliant Commander / Mentor Figure", "Internal Schism / Factionalism Among Former Allies",
"Dual/Parallel Timeline Narrative", "Sworn Brotherhood", "The Pioneer / Frontier Spirit"), their
stored embeddings averaged. That stands in for the Analyst's free text, which would be embedded;
it shows the mechanism, not the exact pool [I]. Today's trope arm then runs as written, with the
reader's own 48 books left out [M `08`, `10`].

- **Reach.** 328 works are linked to the 20 nearest tropes: 167 science fiction or fantasy, 15
  History. Of the 38 History works the reader has not read, **23 are linked to none of the 20
  nearest tropes**, so they cannot enter the pool at any pool size.
- **Where the reachable History works rank** in today's order: 4, 75, 84, 118, 125, 145, 193,
  198, 199, 234, 248, 251, 267, 298, 312.

| Pool size (today's order) | History works in it | Of them with no science fiction or fantasy tag |
|---|---|---|
| 10 | 1 | 1 |
| 30 (today: limit 10 x over-fetch 3) | 1 | 1 |
| 60 | 1 | 1 |
| 100 | 3 | 2 |
| 150 | 6 | 3 |
| 200 | 9 | 6 |
| 328 (everything reachable) | 15 | 11 |

Today's pool of 30 holds 18 science fiction or fantasy works and 1 History work. A re-ranking
applied after that pool has one history book to move. Widening the pool helps slowly: a pool of 150
(fifteen times today's over-fetch) holds 3 history books free of a science fiction or fantasy tag,
and 23 of the 38 stay out at any size.

## Where the genre signal enters (the chosen design)

### Three ways to make "move only" work

| | (a) A genre term in the score that forms the pool | (b) A wider pool | (c) A genre arm beside the trope and style arms |
|---|---|---|---|
| What it does | Works carrying a wanted genre are also scored over all their tropes (not only the 20 nearest), and their score is multiplied by a factor below 1 in the same statement that forms the pool | Raise `_POOL_OVERFETCH` (and `_POOL_NEAREST_TAGS`) when genres are named, then re-rank by genre | A third ranked query: works carrying a wanted genre, scored by their best trope, its top `limit x 3` merged into the pool like the style arm's; a genre factor in the final order |
| Reaches the 23 unreachable History works | yes | only by raising the 20-nearest gate too, for every work | yes |
| Removes any book | no: works without the genre keep today's score and compete as today | no | no |
| Pool for `rare_kind` | as (c) | 150 rows to hold 3 clean history books | 59: today's 30 plus 30 genre-arm works (one in both) |
| Statements | one (today's trope statement, widened) | one, larger | two, merged in Python |
| Latency (template) | about 17 to 19 ms against 9 to 14 ms for today's statement [M `11`] | grows with the pool for every request [I] | about the same as (a), two round trips [I] |

The two that reach the right books, (a) and (c), give the same pool and order: (a) is (c) written as
one statement [I, by construction]. The measured order below is the same for both.

**What the genre factor does** (pool as in (c), final order with wanted works' scores multiplied by
the factor; lower scores rank first) [M `10`]:

| Wanted genres | Factor | Top 10: wanted genre | Top 10: science fiction or fantasy tag | Top 10: wanted and no such tag |
|---|---|---|---|---|
| History | 1.0 (no term) | 1 | 5 | 1 |
| History | 0.9 | 5 | 3 | 3 |
| History | 0.85 | 6 | 4 | 3 |
| History | 0.8 | 7 | 3 | 4 |
| History, Biography, Nonfiction | 0.9 | 5 | 3 | 3 |
| History, Biography, Nonfiction | 0.85 | 8 | 4 | 4 |
| History, Biography, Nonfiction | 0.8 | 9 | 4 | 5 |

At a factor of 0.8 the top ten for History holds *I Was Anastasia*, *The Book of Five Rings*,
*Lessons in Chemistry* and *One Day in the Life of Ivan Denisovich* (History, no science fiction or
fantasy tag), *The Pioneers*, *A Bond Undone* and *The Sea Hunters II* (History and a science
fiction or fantasy tag), and three thrillers from today's top ten. Nothing was removed: the
thrillers are there because they score well on the tropes.

### Recommendation: (a), a genre term in the pool score, factor 0.8 (call)

- **Why (a).** It is the only shape that keeps "move only" true and reaches the books: no work is
  removed, works of the wanted genre are pulled in from outside the 20 nearest tropes, and the
  order is one score from one statement. (c) is the same result in two statements; it is the
  fallback if the single statement proves hard to compile-inspect. (b) does not reach most of the
  right books and makes every request slower.
- **Why 0.8.** The scores are close together (today's top ten span 0.098 to 0.102), so a small
  factor moves a lot. 0.8 brought the wanted genre to 7 of the top ten with History alone, and the
  thrillers that fit the tropes best still kept their places. It is a starting value for the eval,
  pinned in one constant, not a tuned number.
- **The query shape** (trope arm; the style arm receives the same factor through the merged map):

```sql
WITH wanted AS (
  SELECT id FROM works
  WHERE EXISTS (SELECT 1 FROM unnest(genres) g WHERE lower(g) = ANY(:wanted_lower))  -- whole tags, case ignored
)
SELECT wt.work_id,
       min((t.embedding <=> :target) * (2.0 - wt.relevance_score))
         * CASE WHEN wt.work_id IN (SELECT id FROM wanted) THEN :genre_factor ELSE 1.0 END AS score
FROM work_tropes wt JOIN tropes t ON t.id = wt.trope_id
WHERE (wt.trope_id IN (:nearest_20) OR wt.work_id IN (SELECT id FROM wanted))
  AND t.embedding IS NOT NULL AND t.status = 'approved'
  AND wt.work_id NOT IN (:held_back)
GROUP BY wt.work_id
ORDER BY score
LIMIT :pool_limit
```

  With no wanted genre the `OR` branch and the factor are not emitted, so the statement is today's
  [I: the test pins it]. The style arm's scores for wanted works get the same factor before the
  merge, so a work found only by style is also moved [I].
- **Cost.** On the template the widened statement took 17 to 19 ms against 9 to 14 ms for today's,
  three runs each, including the target-vector arithmetic [M `11`]. The wanted set is a scan of
  1,186 rows with no index; a GIN index on a lower-cased copy is the step if the catalog grows
  tenfold **(call)**. The target embeddings are unchanged, so no extra embedding call.
- **What the search returns.** Each candidate keeps `genres` and gains `in_wanted_genres`, true or
  false, when genres were requested, so the ranker can see what moved it. An unknown genre is
  dropped and named in the result (`unknown_genres`).

### Is leaving the tags as they are enough? (answer 2, tentative)

The measured order says yes for this purpose. Tags as stored, chosen by the Analyst, brought the
wanted kind from 1 to 7 of the top ten (History alone) or 9 of ten (History, Biography, Nonfiction)
[M `10`]. What goes wrong is not the spelling of tags but wrong tags on single works: three of the
seven History works in the top ten also carry a science fiction or fantasy tag, and one of those,
*The Sea Hunters II*, is non-fiction tagged Science Fiction; History itself is on about thirty novels
[M `05`]. A map from tags to kinds would carry those errors through unchanged.

Two things keep the stored tags workable, both in the Analyst's instruction under the switch
**(call)**:
- **A closed list.** The Analyst is shown the 77 genre tags on five or more works (87% of all tag
  uses) and writes exact tags from it, as it already does for style tags. The run-together variants
  (Fantasyromance, Youngadult) and the long tail are missed; they are on few works.
- **No audience or umbrella tags as targets.** "Fiction" (241 works), "Young Adult" (251) and
  "Adult" (35) are on too many works of every kind to say what kind a reader wants; the instruction
  says to name them only when the reader asks for them.

If the first look shows the Analyst choosing tags badly from the list, a map is the next step and
would sit behind the same argument. That would come back to the owner then, with the eval's numbers.

### Who supplies the genres (open question 1)

- **The Analyst.** `Targets` gains `genres: list[str]`, "kinds of book the reader wants, as exact
  genre tags from the list". With the switch on, its instruction gains the list (rendered like
  `{style_tags}`) and two lines: name genres when the request or the profile shows a kind the reader
  wants, preferring genres with more liked than rated low; never write a genre only because it is
  common in the catalog. Per answer 4 there is no field for genres to avoid.
- **The reader profile.** Its genre entries gain `liked` and `rated_low` by the function its tropes
  use (`rank_items`) and are ranked like tropes. This changes the profile switch's output, so it is
  done behind the genre switch, and the #258 comparison stays readable **(call)**.
- **The Librarian** copies the Analyst's genres into its candidate search, as it copies tropes, and
  may pass genres the reader names. Its instruction gains half a line in the delegation step.
- **Why prose is acceptable here.** A genre is a target, like a trope: if the Librarian drops it,
  the search is today's, never worse. The eval counts how often that happens (`genres_to_search`).
  What must hold is in code: the presenting tool's refusals, and later the reader's stated
  constraints (PR #269, if approved).

### Relation to PR #269 question 6

PR #269 asks whether a stored constraint should also remove books by genre, and recommends "not in
slice 1" so that its slice measures one change [V branch `docs/182-conversation-state-design`,
question 6]. This design does not depend on #269's answers and does not answer that question for
it. Under the owner's answer 4, genre search never removes a book; a genre the reader asks to avoid
is a stated constraint, which is #269's subject. If #269 is built, such a constraint can be applied
in code by the candidate tools; the measured collateral argues for care there: excluding every work
tagged Fantasy would drop 354 of 376 science fiction works, 133 of 171 romance works and 17 of 59
history works [M `06`].

## Slice 2: the Critic judges fit to the reader

### The division of roles

| Stage | Its job | Soft or hard | Where it lives |
|---|---|---|---|
| Analyst | Says what to look for, broadly; may add a stretch the reader might not know they like; never excludes a genre **(owner, 2026-12-26)** | soft | model, from the profile and the request |
| Search | Supplies candidates; wanted genres move works up and pull them in; removes nothing for genre (slice 1) | soft for genre | code |
| Critic (or the Librarian when it ranks alone) | Judges each candidate for this reader; ranks lower, or drops with a stated reason, a candidate the reader's record says is a kind they rate low; may keep a stated exception **(owner, 2026-12-26: "the Critic might though")** | judgement, per book, with a reason | model, reading data fields on each candidate |
| Presenting tool | Enforces only hard rules (below) | hard | code |

Today's placement puts the reader's dislikes in one place only: the Analyst's choice of targets.
The new placement keeps that and adds a check where a book is chosen.

### What each candidate carries (data, computed in code)

The candidate tool, with the Critic switch on, adds to each candidate a `reader_record`, computed by
the same reads the profile uses (`reader_profile/reads.py`), names and counts only:
- `genres`: for each of the candidate's genres that the reader has read at least once: `{genre,
  books, liked, rated_low}`, with `liked` and `rated_low` by ADR-103's baseline rule.
- `tropes`: the same for each trope the candidate already returns in `tropes` (its top tropes).
- `styles`: the same for each of the candidate's own style tags.
- `basis`: the profile's "rated", "reads_only" or "thin", so a thin record is read as weak.

Fields, not prose, so whoever ranks sees them: the Critic, or the Librarian when it skips the Critic.
`get_work_details` gains the same block, because the Critic can also search directly
[V `services.py:244-249`]. For ten candidates this is a few hundred tokens [I].

### What is judgement, and what the Critic may do

- **Judgement:** whether a candidate of a kind the reader rated low is still worth offering (a reader
  who rated space opera low might like a quiet first-contact novel), and the reason.
- **May drop, with a reason** **(owner, 2026-12-26)**. A Critic that drops is not a search exclusion,
  and the eval's `no_unasked_exclusions`, which reads only search arguments, would not see it. So the
  drop must be visible: the Critic names each dropped candidate and its one-line reason in its answer
  ("set aside: tagged Fantasy; this reader rated 24 of 28 fantasy books low"). The rule in its
  instruction: drop only on the reader's record (rated low is more than liked and is about half the
  books or more, the profile's own threshold [V `analyst_profile.md:24-27`]), never on a single
  rating, and say so. **(call)** The alternative is "rank lower only", which keeps every book in play
  and relies on the order.
- **When the whole pool is set aside:** the Critic already recommends fewer than three when fewer are
  sound [V `critic.md:31-34`], and the Librarian calls the Explorer when internal candidates are poor
  [V `librarian.md:36-38`]. Slice 2 adds one line: when the Critic set candidates aside for the
  reader's record, it says so, so the Librarian can go to the Explorer instead of presenting the
  set-aside ones.

### What the presenting tool still enforces in code

`present_recommendations` keeps its refusals: the title check (ADR-073), recently pitched
(`cooldown`), `dismissed`, `already_read`, and the series order refusal when #300's Librarian slice
lands [V `2026-12-23-series-and-position-design.md:1175-1182`]. A constraint the reader stated is
enforced in code when PR #269's stored list exists. **Ratings are never a refusal there**: a book of
a low-rated kind may be presented, because the Critic may keep it as an exception and the reader
may ask for it.

### Cost and measurement

- The Critic call already exists; this adds input tokens, not a call.
- Its own switch, `CHAT_READER_AWARE_CRITIC`, off by default: the #258 comparison measures the
  Analyst-side placement and slice 1 measures supply, and each must be readable on its own.
- The eval's `rated_low` and `rare_kind` cases already check picks against the low-rated kind
  [V branch `evals/cases/generic.toml:289-309`]. Comparison: slice 1 on plus slice 2 on, against
  slice 1 on alone.

### Why complementary, not either-or

A reader-aware Critic can turn down a bad pick but cannot create a good one: for the `rare_kind`
reader today the pool of 30 holds 18 science fiction or fantasy works and 1 history work [M `08`].
Genre search fixes the pool; then three of the top ten are still tagged science fiction or fantasy
[M `10`], and the Critic is the check on those. The residual of "move only" is exactly this: when
too few books of the right kind score well, a book of the wrong kind can still be picked, and only
the Critic stands in the way.

## Goals

1. A search can name wanted genres, and works of those genres move up and are pulled into the pool,
   with no work removed.
2. The `rare_kind` reader's open request returns history, measured by the eval.
3. With the switch off, nothing changes: the bytes each model receives, the tools' results, the
   queries made.
4. Genres never remove a book in the search; only the Critic may set one aside, with a reason.
5. The Critic, or the Librarian when it ranks alone, sees for each candidate how this reader rated
   books of its genres, tropes and style (slice 2).
6. Each slice is measured on its own, on one revision, against the configuration it changes.

## Non-goals

- A per-work fiction/non-fiction fact (answer 3), and any change to how tropes are scouted for
  non-fiction.
- Canonical kinds (answer 2), for this slice.
- A work-level embedding: it needs an embedding call for every work, a vector column and a
  migration, and a single vector per work mixes a book's kind with its subject [I]. Not ruled out
  for later.
- Cleaning or re-scouting the genre tags. The data shows they need it; that is catalog work.
- Genres to avoid as a search argument (answer 4).
- Changing the fallback writer or pruning fallback rows (open question 4).

## Anti-goals (a failure even if it works)

- A genre the reader did not ask to avoid removes a book in the search.
- The Critic sets a book aside without a reason anyone could read.
- The search gets slower for requests that name no genre.
- The Librarian's instruction grows by more than a line or two.
- Genre search and the reader-aware Critic are measured together and their effects cannot be told
  apart.

## Constraints

- **(owner, 2026-12-26)** Move only; stored tags; no fiction/non-fiction cut; the Analyst never
  excludes, the Critic may.
- The reader-profile rule: a low-rated kind may steer targets and must never become a search
  exclusion the reader did not ask for [V branch `feat/258-eval-reader-profile`,
  `src/agentic_librarian/evals/scorers.py:743-801`].
- A rule that must hold lives in code, not prose (ADR-073; PR #269, "Intent and why").
- An off switch reproduces production exactly (ADR-103's pattern, `agents/switches.py`).
- No database session is open during a network call (ADR-059) [V `server.py:190-198`, `:252-254`].
- pg-only SQL is compile-inspected locally and executed in `db_integration` tests in CI
  (`CLAUDE.md`, rule 4).
- No new dependency, no migration.

## Testing

Per `docs/testing_strategy.md` and `CLAUDE.md`: TDD, assertions on every promised side effect.

**Slice 1, unit:**
- The genre matcher: whole tag, case ignored, unknown tags reported, blank and non-text entries
  ignored, a model-sent string in place of a list handled.
- The trope statement compiled with `postgresql.dialect()`: with genres, the `OR` branch and the
  factor are present and the held-back filter still applies before `LIMIT`; with no genres the SQL is
  byte-identical to today's.
- "Move only" as a probe of the rule itself: on a fixture, every work outside the wanted genres
  keeps exactly the score it has with no genres named, and a work leaves the result only when
  higher-scored works outnumber the limit. No code path drops a work for its genres.
- The style arm's scores for wanted works carry the same factor.
- The off switch: tool schemas, the Analyst's instruction and `Targets` schema, the profile's
  output and the search's statements are byte-identical to today's.
- The profile's genre entries carry `liked` and `rated_low` computed by `rank_items`, with the
  `rare_kind` persona's books as a fixture (History first, Fantasy last among rated entries).

**Slice 1, `db_integration` (CI):** the widened statement executed on Postgres against seeded works:
a wanted work outside the 20 nearest tropes enters the pool; an unwanted work with a better score
still ranks above a wanted one when the factor does not close the gap; a held-back work never
appears.

**Slice 2, unit:** each candidate's `reader_record` computed from fixture reads, with names and counts
only; the Critic instruction renders the new rules only with its switch on.

## How it is measured

- **The target:** the three `rare_kind` cases (`generic-next-read-book-club-rare-kind`, the
  `ratings.toml` open request, and the hold-out case), failing today on both sides
  [R ADR-108 residuals; V branch `evals/cases/generic.toml:289-309`, `:454-473`].
- **One eval change first, in its own PR:** the picks check only says "no science fiction or
  fantasy", so a pick of a thriller passes it. A positive check, `must_have_genres` (at least one
  pick in the wanted kind, fragments such as `history`, `biograph`, `nonfiction`), makes the case say
  what it wants **(call)**. It changes the case-set hash, so it goes in before the comparison.
- **New counts:** `genres_to_search` (share of the Librarian's candidate searches that carry
  `target_genres`, like `styles_to_search`), and the share of returned candidates
  `in_wanted_genres`. For slice 2, the number of candidates the Critic set aside and whether each
  carried a reason (read from its answer; a judge question if code cannot read it) **(call)**.
- **Switch-on rule:** open question 2.
- **Cost:** a free first look at the three cases (the free preflight shows the profile's genres);
  then the paired comparison, about $8.51 a side by the suite's estimate and about $3.76 a side at
  the first baseline's measured cost per step [R PR #324]; inside the $60 monthly budget.

## Order of work

| In flight | Touches | Relation |
|---|---|---|
| #258 reader-profile comparison (PR #324, about to run) | the Analyst's profile, eval cases | **Must come first.** Slice 1 depends on the profile (the `rare_kind` reader names no kind) and adds genre ratings to it behind its own switch. Building can start alongside; nothing of slice 1 merges until the comparison has run. |
| #182 / PR #269 conversation state (design, not approved) | who supplies exclusions; the candidate tools apply a stored list | No conflict: slice 1 adds no exclusion. Both edit the search tool's argument list; whichever merges second rebases. |
| #189 / #190 provider-neutral backend | the tool registry, the Claude backend's tool definitions | A new argument flows through signatures [V `tool_registry.py`; `backends/claude_tools.py:80-92`]; the registry's drift test catches a miss. Parallel. |
| #300 series: order-matters (PR #333) | series tables, a scout, a report | Does not touch the search. Parallel. |
| #300 series: the Librarian slice (designed, not built) | `get_recommendation_candidates` gains series fields and swaps a later volume for the next; the Analyst's answer gains a field; the Critic's series rule goes [V `2026-12-23-series-and-position-design.md:1150-1182`] | Same files (`agents/candidates.py`, `agents/schemas.py`, `critic.md`), other parts. It changes curation after the search, not the search's ranking. Parallel; the second to merge rebases, and neither comparison includes the other's switch. |

Is the search function about to be changed by another slice? Not its ranking statement: #269 changes
where exclusions come from, #300 what happens to candidates after the search [I from both designs].
Slice 1 is the only planned change to the ranking statement.

## Slices

1. **Slice 1: wanted genres move works, inside the pool score.** `target_genres`; the genre term and
   the widened reach in the trope statement; the same factor on the style arm; `in_wanted_genres` and
   `unknown_genres`; the Analyst's `genres` field and genre list; the profile's genres with liked and
   rated-low counts; all behind `CHAT_GENRE_SEARCH`. Plus `must_have_genres` and `genres_to_search` in
   an eval PR before it. This is the smallest change that can make the `rare_kind` reader's picks
   right, because the failure is supply and the reader names no kind.
2. **Slice 2: the reader-aware Critic**, behind `CHAT_READER_AWARE_CRITIC`.
3. **Later, each its own design if wanted:** a map of tags to kinds if the eval shows the Analyst
   choosing tags badly; a scout-decided fiction/non-fiction fact with a look at tropes on
   non-fiction; cleaning the genre tags; pruning the 459 leftover fallback links; a work-level
   embedding.

## Rollout

Each slice: build behind its switch, off in production; CI; the free first look; the paired
comparison on one revision; the owner reads the comparison; switching on in production is a
separate go-ahead (an environment setting, no migration, no data change).

## Residual risks

- **A book of the wrong kind can still be picked.** With "move only", when too few books of the
  right kind score well, the wrong kind stays near the top: three of the top ten carry a science
  fiction or fantasy tag even with genre search [M `10`]. Slice 2 is the check.
- **Tag noise.** About half of the History works are novels, and some history books carry a fantasy
  or science fiction tag [M `05`]. The `rare_kind` cases can fail on noise in a right pool.
- **The factor is untuned.** 0.8 is a starting value from one reader's numbers; the eval tunes it.
- **The Librarian may drop the genres** between the Analyst and the search. Measured by
  `genres_to_search`; the cost is today's behaviour.
- **The stand-in targets are not the Analyst's.** The measured pools use stored trope embeddings,
  not the Analyst's free text; the first look is the check.
- **A Critic that drops may drop too much.** The reason line makes it visible; the eval counts it.
- **Production may differ from the 2026-12-15 template.** A read-only count on production
  (pre-approved for SELECTs) before slice 1 builds would confirm the shape.
- **One made-up reader, three cases.** It shows the mechanism, not how often real readers meet it.

## Appendix: the measurement files

In the author's scratch folder `design-334/` (not committed; recorded here so the numbers can be
re-run): `01_genre_overview` (tags, frequencies, genres per work), `02_tag_tail` (the tail),
`03_export_works` with `03_works.jsonl` (per work: genres, moods, linked tropes with status and
embedding flag), `04_analyse.py` (kinds, overlaps, non-fiction, fallback, with the repo's fallback
predicate), `05_history_and_fallback` (History and Nonfiction works by title), `06_fallback_detail.py`
(fallback links, collateral of a Fantasy exclusion), `07_persona_genres.py` (the `rare_kind`
persona's genres, from its file on PR #324), `08_trope_arm_simulation` and `09_restricted_all_tropes`
(the trope arm today and narrowed), `10_move_only` (History ranks by pool size, the genre arm and the
factor), `11_timing` (`EXPLAIN ANALYZE` of today's statement and the widened one). Each has a `.sql`
or `.py` file and a `.out` file. All ran on `eval_base_20261215` with
`default_transaction_read_only=on`.
