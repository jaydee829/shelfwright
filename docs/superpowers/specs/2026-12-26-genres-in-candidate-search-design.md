# Genres in the candidate search, and the Critic's part in fit to the reader (GH #334)

Design. Status: draft for owner approval (2026-12-26). Nothing is built, and nothing here changes
the app, its data or its prompts. Items marked **(owner)** were said by the owner on issue #334 or
in the coordinator's relay of his words on 2026-12-26 and are not reopened. Items marked
**(call)** are the author's choices; correct any of them.

Evidence markers:
- **[V `path:line`]** read in the code at that place on `origin/main` (c0f44c3), or on a named
  branch: `feat/258-eval-reader-profile` (5f94d53, draft PR #324), `feat/300-series-order`
  (PR #333), `docs/182-conversation-state-design` (PR #269).
- **[M `file`]** measured by the author on 2026-12-26 on the local eval template database
  `eval_base_20261215` (a copy of the production catalog taken on 2026-12-15), read-only
  (`default_transaction_read_only=on`), catalog tables only (`works`, `work_tropes`, `tropes`,
  `work_style_tags`). No reader table was read. The SQL, the scripts and their outputs are in
  the author's scratch folder `design-334/`, named in the appendix. Production was not measured.
- **[R]** read in a posted result or note (an issue, a PR body, an ADR), named there.
- **[I]** the author's inference, not checked by running anything. **[A]** assumed or
  remembered, not checked.

What was run: the read-only catalog queries above, and two Python scripts that read their output
with the repo's own pure functions (`etl/trope_predicate.is_fallback_trope_name`,
`reader_profile/ranking.genre_counts`). Not run: any test, any model call, any embedding request,
any request to Hardcover, Google Books or Open Library, any eval run, anything against production.

Words used here:
- A **work** is one book as the catalog knows it. Its **genres** are the text tags stored in
  `works.genres`, cleaned on the way in by `etl/tag_cleaning.clean_genres`.
- A **kind** is what a reader means by "a history book" or "science fiction": a reader's word, not
  a stored tag. The design asks whether the catalog needs a small list of kinds (question 2).
- A **trope** is a narrative pattern linked to a work (`work_tropes`), with an embedding.
  A **fallback trope** is a genre or mood stored as a trope row because the work had no real
  tropes when it was saved (`etl/persist.py`).
- The **Librarian** is the chat agent the reader talks to. The **Analyst** turns the request into
  search targets. The **Critic** ranks candidates. The **Explorer** searches the web.
- The **candidate search** is `search_internal_database`, which the tool the Librarian and the
  Critic call, `get_recommendation_candidates`, wraps.
- The **reader profile** is what `get_reader_profile` gives the Analyst when the switch
  `CHAT_READER_PROFILE` is on (ADR-103, off in production).
- The **eval** is the Librarian eval suite (ADR-095, ADR-106, ADR-108): scripted conversations
  with made-up readers, scored by code and by a judge. The **`rare_kind` reader** is the made-up
  `book_club_rare_kind`, added on PR #324: 28 science fiction and fantasy novels, 24 rated one or
  two stars, and 20 narrative history books, 19 rated four or five. Its three cases are tagged
  `rare_kind` and are expected to fail today.

## Questions for the owner

Each question has the recommended answer and the alternative. A reply such as "1 yes, 2 yes,
3 yes, 4 yes, 5 yes, 6 yes, 7 yes, 8 yes" accepts them all.

1. **Narrow or nudge: do wanted genres restrict the pool, or only move books up?**
   **Recommended: restrict (option A), with two safeguards.** When a search names wanted genres,
   only works carrying one of them are ranked, and inside that set every trope of each work is
   scored, not only the 20 tropes nearest the targets. If fewer works than asked for are found,
   the rest is filled from today's unrestricted ranking, and each such candidate is marked as
   outside the wanted genres. Why: measured on the template with a stand-in for the Analyst's
   history targets, today's pool of 30 held 18 science fiction or fantasy works and 1 history
   work; restricted to works tagged History it held 30 History works, 16 of them free of any
   science fiction or fantasy tag [M `08`, `09`]. A nudge (option B) cannot reach most history
   books at all: 23 of the 38 History works the reader has not read are not linked to any of the
   20 nearest tropes, so no boost can lift them [M `08`].
   *Alternative:* B, a nudge, which leaves today's reach and only re-orders; or A with a fixed
   "discovery share" (say 2 of every 10 candidates always from outside the wanted genres).

2. **Which genre vocabulary?**
   **Recommended: the stored tags as they are, chosen from a closed list (call).** The Analyst
   is shown the genre tags carried by five or more works (77 tags, which cover 87% of all genre
   tags on works) and writes exact tags from that list, as it already does for style tags. The
   tool matches tags whole and without regard to case, and ignores (and reports) a tag that is not
   in the catalog. Why: a list of canonical kinds (option C) would not fix the noise that matters
   most. 354 of the 376 works tagged Science Fiction are also tagged Fantasy [M `06`], and a
   history book by Clive Cussler is tagged Science Fiction; a mapping from tag to kind keeps both
   errors. *Alternative:* C, a hand-written map from the 77 frequent tags to about 15 kinds, used
   by the search and shown to the Analyst instead of tags.

3. **Who supplies the genres?**
   **Recommended: the Analyst, in a new `genres` field of its answer; the Librarian may also pass
   genres the reader names ("a history book") directly.** For the `rare_kind` reader, who names
   no kind, only the Analyst can supply them, from the reader profile. That needs the profile's
   genre list to carry the same `liked` and `rated_low` counts its tropes carry: today it is a
   plain count, and History comes fourth, behind Fantasy, Science Fiction and Adventure, with
   nothing to say it is the kind this reader likes [M `07`; V `reader_profile/ranking.py:393-397`].
   The Librarian copies the Analyst's genres into its search call as it copies tropes today; the
   eval counts how often it does, and a dropped genre falls back to today's search, never to
   something worse. *Alternative:* the search tool reads the Analyst's answer from the turn's state
   in code, with no copy by the Librarian. Better, but it depends on where conversation state ends
   up (#182, PR #269) and on the provider-neutral backend (#189), so it is left to them.

4. **Avoided genres: stated by the reader only, or also kinds the reader rated low?**
   **Recommended: stated by the reader only, and not in the first slice at all.** A kind rated low
   steers targets and the Critic's ranking (question 8); it never becomes an exclusion the reader
   did not ask for, which is the reader-profile rule the eval's `no_unasked_exclusions` checks.
   Excluding by a stored tag is also risky with these tags: dropping every work tagged Fantasy
   would drop 354 of 376 science fiction works, 133 of 171 romance works and 17 of 59 history
   works [M `06`]. A genre the reader asks to avoid is a second slice, built on whatever PR #269
   decides for stored constraints. *Alternative:* add `exclude_genres` to the search in the first
   slice, for reader-stated constraints only.

5. **Fiction and non-fiction: a genre like any other, or a first cut of its own?**
   **Recommended: a genre like any other for now; a per-work "fiction or non-fiction" fact, decided
   once by a scout, is a later slice (option D).** The stored tags cannot make this cut: only 17
   works are tagged Nonfiction, and of the 25 works tagged Nonfiction or Juvenile Nonfiction, 7 are
   novels (among them *A Dance with Dragons*, *Reaper Man* and *Treasure Island*) [M `05`].
   Every one of the 21 works that look non-fiction by their tags carries real tropes, 7 on the
   median [M `04`], which is the owner's point that tropes sit on non-fiction. *Alternative:*
   build the scout-decided fiction/non-fiction field first, before any genre search.

6. **How is it measured, and what switches it on?**
   **Recommended: a new switch, `CHAT_GENRE_SEARCH`, off by default, measured in the eval as
   reader profile on plus genre search on against reader profile on alone, on one revision.**
   It is switched on when the three `rare_kind` cases go from failing to passing in most repeats,
   the `rated_low` cases are not worse, and no other code scorer is worse beyond the noise the
   paired comparison reports (ADR-106). By the suite's own estimate that is about $8.51 for each
   side; at the first baseline's measured cost per step it is nearer $3.76 a side (76 steps, 3 repeats, $0.0165 a step) [R PR #324]. A
   free first look at the three `rare_kind` cases alone comes first. *Alternative:* compare
   genre search against today's production configuration (profile off), which mixes two changes.

7. **Does it replace the genre-as-trope fallback rows?**
   **Recommended: no; leave them for their own cleanup.** In the template no work depends on
   fallback rows alone: all 1,186 works have at least one real trope [M `04`]. What remains is
   459 fallback links on 133 works that also have real tropes [M `06`]; the existing prune
   (`scripts/clean_catalog.py --prune-fallbacks`, ADR-052) is the tool for those, after a
   read-only count on production. Genre search does not need them gone. *Alternative:* remove the
   fallback writer in `etl/persist.py` in the same slice, so new works never get such rows.

8. **What is the Critic's part? (the owner's question)** The owner asked: "What is the Critics
   role in this? Shouldn't it be looking at suggestion from the Analyst and saying 'they don't like
   fantasy, don't suggest that'? Whereas the Analyst is much more open, allowing the discovery of
   new things the reader might not know they like?" **(owner)**
   Today the Critic judges fit to the targets, not fit to the reader: no tool it holds shows the
   reader's record for a kind, and nothing after the Analyst checks a pick against what the reader
   rated low (see "The Critic today").
   **Recommended: yes to that division, built second, behind its own switch.** Each candidate the
   candidate tool returns gains the reader's record for that book's genres, its strongest tropes
   and its style tags (how many such books the reader read, liked and rated low). The Critic,
   or the Librarian when it ranks without the Critic, ranks a candidate lower with a stated reason
   when its kind is one the reader rated low, and may keep it as a stated exception. It does not
   drop on a rating: only code drops, and only for what the reader asked. The two changes do
   different jobs: a reader-aware Critic can turn down a bad pick but cannot create a good one when
   the pool holds only the wrong kind, and genre search fixes what is in the pool. Genre search
   comes first because the measured failure is one of supply. *Alternative:* build both in one
   slice with two switches and measure the four combinations (about twice the eval cost), or build
   the Critic first.

## Intent and why

A reader who wants a history book should be offered history. Today the catalog search cannot be
asked for a kind of book: it matches the tropes and styles the Analyst writes, and a trope that
history books carry is carried by many novels too. So the common kind comes back whatever is asked
for. The owner: "Adding in genres would narrow things." and "Maybe we need to add in the genre
piece now as opposed to later?" **(owner)** He also named the structural problem behind it: "tropes
go into non fiction works and that isn't really the right structure but I've let it go because
it's still somewhat informative." **(owner)**

His second question (question 8) widens the design: even with the right pool, nothing after the
Analyst asks whether a candidate suits this reader. Both halves are here; the order is question 8.

## Today, traced through the code

### The candidate search

- `search_internal_database(target_tropes, target_styles, limit, exclude_tropes,
  exclude_styles)` [V `src/agentic_librarian/mcp/server.py:231-238`]. There is no genre argument.
- **Trope arm.** The target texts are embedded and averaged; the 20 approved, embedded tropes
  nearest that average are found; works linked to them are scored by their best link (cosine
  distance times a penalty for low link relevance) and the best `limit x 3` are kept
  [V `server.py:122-123`, `:128-142`, `:267-281`]. A work linked to none of the 20 tropes cannot
  enter the pool, however good a fit it is.
- **Style arm.** Requested styles are mapped to vocabulary tags and tagged works are ranked by how
  many they carry [V `server.py:283-291`; `style_vocab/reads.py:413-445`]. The style arm filters
  its rows in Python, so a work set could be passed to it as easily as the excluded set is today
  [V `style_vocab/reads.py:433-439`].
- **Exclusions.** Each negative target is embedded and every candidate's best distance to it is
  measured; a candidate at least as close to a negative as to the positives is dropped, a near
  miss is ranked last [V `server.py:166-187`, `:296-311`].
- **Held-back books** (on the To Read list, dismissed, pitched recently) are removed inside the
  ranking statements, before the limit [V `server.py:261-265`, `:140-141`]. This is the pattern a
  genre restriction must follow: a filter applied after the limit would leave nothing.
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

`clean_genres` reduces a BISAC path to its deepest segment, maps known spellings to one form, splits
known combinations ("science fiction fantasy" becomes Science Fiction and Fantasy) and drops
"Fiction" when a more specific genre remains [V `etl/tag_cleaning.py:30-38`, `:81-89`;
`etl/tag_maps.py:52-65`, `:96-97`]. Two details matter here: "historical fiction" becomes
`Historical`, a different tag from `History` [V `tag_maps.py:38`], and an unknown tag is kept in
title case, which is why the long tail exists [V `tag_cleaning.py:67`].

### The Critic today

- **Its instruction:** get candidates for the target tropes and styles, read details, check
  re-reads, "Rank candidates by similarity to Target Vibes", treat session constraints as hard
  filters, apply the series rule, justify each pick from its tropes, recommend three, or fewer if
  fewer are sound [V `agents/prompt_files/critic.md:5-34`].
- **Its tools:** `search_internal_database`, `get_work_details`, `check_reading_history`,
  `get_recommendation_candidates` [V `agents/services.py:244-249`]. `check_reading_history` gives the
  reader's rating of one named book [V `server.py:560-590`]; a re-read candidate carries the
  reader's rating of that book [V `agents/candidates.py:116-123`]. No tool gives the reader's record
  for a kind, a trope or a style, and the reader profile is held by the Analyst alone, and only
  with the switch on [V `agents/services.py:174-188`].
- **So:** the Critic judges how well a candidate fits the targets, not how well it fits the reader.
  The reader's low-rated kinds act only through the Analyst's choice of targets, and nothing after
  that checks a pick against them [V the files above].
- **In the web chat the Critic is optional.** The Librarian holds `get_recommendation_candidates`
  itself and may rank and present without calling the Critic [V `services.py:320-330`;
  `librarian.md:30-35`]. That is why PR #324 added a count of how often the Analyst is consulted,
  and the same holds for the Critic [I].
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
on 29 (with Historical Fantasy and Historical Fiction), Nonfiction on 17, Biography on 14
[M `01`, `05`]. The tail is noise of every sort: places ("Boston Mass"), cast ("Albinos And
Albinism"), whole BISAC strings that escaped splitting ("Action Adventure Epic Fantasy Fiction
Horror Humorous"), and reading-list labels ("To Read", "Bookclub") [M `02`].

**The big kinds and how they overlap.** A work counts in every kind it matches; the patterns are
the author's and are listed in the script [M `04`].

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
issue's "about 48" used a wider definition) [M `04`]. Read by title, about half are narrative
history (*1776*, *Dead Wake*, *Bunker Hill*, *The Wright Brothers*) and the rest are novels the
sources tagged History (*Ancillary Justice*, *Outlander*, three Discworld novels, *Lessons in
Chemistry*) [M `05`, I by title]. Only 14 carry no tag that also marks fiction; 13 carry History and
nothing else.

**Non-fiction.** 104 works carry a non-fiction family tag, but 83 of them also carry a tag that
marks fiction. 21 look non-fiction by their tags. All 21 carry real tropes, 7 on the median and 14
at most; none relies on fallback rows [M `04`].

**Fallback rows.** No work relies on fallback rows alone: every work has at least one real,
approved, embedded trope. 133 works carry fallback rows beside real ones: 459 links over 60
names, 262 of them a genre of the work and 197 a mood. The commonest: Romance 55, Dark 38,
Fantasy 26, Science Fiction 23, Adventurous 23 [M `04`, `06`]. Real searchable links: 9,399.
Every work is reachable by the trope arm and 1,129 are style-tagged.

**The `rare_kind` reader's profile genres.** The made-up reader's 48 books all match catalog works
by title [M `07`, from the persona file on PR #324, no reader table read]. The profile's six genres
as built today, by count: Fantasy 28, Science Fiction 27, Adventure 26, History 21, War 20, Space 19.
With the reader's ratings counted (4 or 5 as liked, 1 or 2 as rated low, an approximation of
ADR-103's baseline rule): Fantasy liked 0 and rated low 24; Science Fiction 0 and 23; Adventure 3
and 20; History 19 and 1; Nonfiction 7 and 0 (eleventh by count, so not shown today).

**What the search does for that reader** [M `08`, `09`]. A stand-in for the Analyst's targets,
with no model call: the five approved tropes most common on the reader's liked history books
("The Brilliant Commander / Mentor Figure", "Internal Schism / Factionalism Among Former Allies",
"Dual/Parallel Timeline Narrative", "Sworn Brotherhood", "The Pioneer / Frontier Spirit"),
averaged, then today's trope arm with the reader's own books left out. The real Analyst writes free
text, which is embedded, so this shows the mechanism, not the exact pool [I].

| Search | Pool | Science fiction or fantasy tag | History tag | History, no science fiction or fantasy tag |
|---|---|---|---|---|
| Today (20 nearest tropes, pool of 30) | 30 | 18 | 1 | 1 |
| Restricted to History, 20 nearest tropes | 15 | 4 | 15 | 11 |
| Restricted to History, every trope of each work scored | 30 | 14 | 30 | 16 |

328 works are reachable through the 20 nearest tropes, 167 of them science fiction or fantasy and
15 History. Of the 38 History works the reader has not read, 23 are linked to none of the 20 nearest
tropes. The restricted top ten (every trope scored) holds seven works with no science fiction or
fantasy tag, among them *The Book of Five Rings*, *The Men Who United the States* and *Born to Be
Hanged*, and three that carry one (*The Pioneers*, *A Bond Undone*, and *The Sea Hunters II*, a
non-fiction book tagged Science Fiction).

**What this means.**
- A restriction moves the pool from the common kind to the wanted kind. A nudge alone cannot,
  because most of the wanted works are outside the trope arm's reach.
- The 20-nearest-tropes gate must be lifted inside a restriction, or the pool is half as large.
- Tag noise remains inside the restricted pool: some History works are novels, and some carry a
  fantasy or science fiction tag. The `rare_kind` picks check fails any pick with such a tag, so
  even a right pool can fail a case on noise. A reader-aware ranking (question 8) would rank
  *The Pioneers* low for this reader because it is tagged Fantasy, which this reader rated low.
- The fallback rows are not what stands in the way.

## Goals

1. A search can name wanted genres, and the candidates it returns are works of those genres when
   the catalog holds enough of them.
2. The `rare_kind` reader's open request returns history, measured by the eval.
3. With the switch off, nothing changes: the bytes each model receives, the tools' results, the
   queries made.
4. Genres the reader did not ask to avoid never remove a book.
5. The Critic, or the Librarian when it ranks alone, can see for each candidate how this reader
   rated books of its kind, and says why it ranks one lower (second slice).
6. Each slice is measured on its own, on one revision, against the configuration it changes.

## Non-goals

- A per-work fiction/non-fiction fact, and any change to how tropes are scouted for non-fiction
  (question 5; a later slice).
- A work-level embedding (option E).
- Cleaning or re-scouting the genre tags themselves. The data shows they need it; that is catalog
  work of its own.
- Genres to avoid (question 4; second or third slice).
- Changing the fallback writer or pruning fallback rows (question 7).
- Showing the reader which genres were searched. The Librarian already says what it looked for.

## Anti-goals (a failure even if it works)

- A kind the reader rated low removes books the reader did not ask to lose.
- A reader who names nothing gets only one kind for the rest of the conversation: the restriction
  is per search, and a later open search may name other genres or none.
- A wanted genre with few works leaves the reader with fewer picks than today: the fill from the
  unrestricted ranking prevents that.
- The search gets slower for every request because some requests name genres.
- The Librarian's instruction grows by more than a line or two.
- The Critic refuses a book because of a rating, without a reason the reader could read.
- Genre search and the reader-aware Critic are measured together and their effects cannot be told
  apart.

## Constraints

- **(owner)** The design comes first; nothing is built from the issue alone (#334).
- The reader-profile rule: a low-rated kind may steer targets and must never become an exclusion
  the reader did not ask for [V branch `feat/258-eval-reader-profile`,
  `src/agentic_librarian/evals/scorers.py:743-801`].
- A rule that must hold lives in code, not prose (ADR-073; PR #269, "Intent and why"). A target
  may stay in prose: tropes already do.
- An off switch reproduces production exactly (ADR-103's pattern, `agents/switches.py`).
- No database session is open during a network call (ADR-059): the search's embeddings are warmed
  before its session opens [V `server.py:190-198`, `:252-254`].
- pg-only SQL (array overlap) is compile-inspected locally and executed in `db_integration` tests
  in CI (`CLAUDE.md`, rule 4).
- No new dependency.

## The options compared

| | A: restrict, fill when short | B: re-rank only | C: canonical kinds | D: fiction/non-fiction first | E: work embedding |
|---|---|---|---|---|---|
| What the search query becomes | `work_id IN (works whose genres overlap the wanted tags)` inside both arms, before the limit; every trope of those works scored; a second, unrestricted query fills a short pool | today's query, then a bonus to the score of works carrying a wanted tag | A or B, with tags replaced by a kind looked up from a map | one boolean filter, then today's search | nearest works by one vector per work |
| Reaches the wanted works outside the 20 nearest tropes | yes | no (23 of 38 History works unreachable for `rare_kind`) | as A or B | no | yes |
| What noisy tags break | a novel tagged History enters a history pool; a history book with no History tag is missed unless filled | the same, more weakly | the same errors, mapped; adds a map to maintain | 7 of 25 Nonfiction-tagged works are novels: the cut is wrong where it matters | no tag noise; a description blends kind with theme [I] |
| Cost and latency | one array-overlap predicate on about 1,200 rows; scoring every trope of a few hundred works; a second query only when short. Not timed [I: small] | negligible | as A or B, plus the map | negligible | an embedding call per work (1,186 now, every new work later), a vector column, a migration, re-embedding on change |
| What the eval can measure | `rare_kind` picks; searches carrying genres; pool share in the wanted genres | the same, smaller expected effect | the same | needs non-fiction cases the suite lacks | everything, after a large build |
| Size | small: one argument, one predicate, one Analyst field, one profile change | smallest | A plus a map and its tests | needs a scout pass first | the large refactor (`memory: work representation embedding gap`) |

**Why A.** It is the only small option that reaches the wanted works. Its risks are bounded: the
fill keeps the pool full, the marker on filled candidates lets the ranker see what they are, and
the switch keeps it out of production until the eval says so.

**Why not B.** Measured: the books are outside the trope arm's reach, so a bonus has nothing to lift.
B with the reach widened is A with a soft edge, and harder to reason about.

**Why not C now.** It costs a map and does not fix the errors that matter (science fiction tagged
Fantasy; non-fiction tagged Science Fiction). It is the right second step if the eval shows the
Analyst choosing tags badly from the list: the map can then sit behind the same argument.

**Why not D now.** The tags cannot make the cut (question 5). A scout that decides it once per work
can, and the owner's concern about tropes on non-fiction belongs with that slice.

**Why not E.** It is the larger refactor, it needs an embedding call for every work, and a single
vector per work mixes the kind of a book with what it is about, so it would not by itself answer
"history, please" [I]. It is not ruled out for later.

## The chosen design, slice 1: wanted genres in the search

### The search

- `search_internal_database` and `get_recommendation_candidates` gain `target_genres: list[str] |
  None = None`. Unset or empty, the search is today's, statement for statement.
- With the switch off, the argument is not offered to the models at all: the tool registry and the
  ADK tool list are built from functions whose signature does not carry it **(call)**. The design
  of how the off path hides it is a build detail; the test is that the off-path tool schemas are
  byte-identical to today's.
- With genres named:
  1. Each requested genre is matched to the catalog's tags whole and without regard to case. An
     unknown genre is dropped and named in the result (`unknown_genres`), so the model can see it.
     If none is known, the search is today's search.
  2. The wanted set is the works whose genres overlap the matched tags, less the held-back works.
  3. The trope arm scores every approved, embedded trope of each work in the wanted set against
     the target vector (no 20-nearest gate) and keeps the best `limit x 3`. The style arm receives
     the wanted set as an allow-list. Exclusions work as today.
  4. If fewer than `limit` candidates survive, today's unrestricted search fills the rest, and each
     filled candidate carries `in_wanted_genres: false`. The others carry `true`.
- **Statement shape.** The wanted set is a subquery (`works.genres && :tags`, case folded), used
  in both arms' `WHERE`, before `LIMIT`, as the held-back set is today. No index is added for
  1,200 works **(call)**; a GIN index on a lower-cased copy is the step if the catalog grows.
- **What the result says.** Each candidate keeps `genres` and gains `in_wanted_genres` (only when
  genres were requested).

### Who supplies the genres

- **The Analyst.** `Targets` gains `genres: list[str]`, "kinds of book the reader wants, as exact
  genre tags from the list". With the switch on, its instruction gains the list of the 77 tags on
  five or more works (rendered like `{style_tags}`) and two lines: name genres when the request or
  the profile shows a kind the reader wants; for an open request, prefer genres with more liked than
  rated low, and never write a genre only because it is common in the catalog.
- **The reader profile.** Its genre entries gain `liked` and `rated_low`, by the same function its
  tropes use (`rank_items`), and are ranked like tropes. This is behind `CHAT_READER_PROFILE`, so it
  changes the profile switch's output: it must land after the #258 comparison has run (see "Order
  of work"), or behind the genre switch too **(call: behind the genre switch, so the #258 result
  stays readable)**.
- **The Librarian** copies the Analyst's genres into its candidate search, as it copies tropes, and
  may pass genres the reader names. Its instruction gains half a line in the delegation step.
- **Why prose is acceptable here, and where the line is.** A genre target is a target, like a trope:
  if the Librarian drops it, the search is today's, never worse. The eval counts how often it is
  dropped (`genres_to_search`). Anything that must hold (a genre the reader asked to avoid) is not
  in this slice, and when it comes it goes through code (PR #269's stored list, if approved).

### Relation to PR #269 question 6

PR #269 asks whether a stored constraint should also remove books by genre, and recommends "not in
slice 1" so that its slice measures one change [V branch `docs/182-conversation-state-design`,
question 6]. This design agrees and does not depend on #269's answers: slice 1 here has no genre
exclusion at all. If #269 is approved and built, a genre the reader asks to avoid becomes one more
kind of stored constraint, applied in code by the candidate tools; that is this design's slice 3.
If #269 is not built, slice 3 adds `exclude_genres` to the search for reader-stated constraints only.
Either way the measured collateral of tag exclusion (question 4) argues for excluding by a kind the
reader named only, matched whole, and for showing the reader what was excluded.

## Slice 2: the Critic judges fit to the reader (question 8)

### The division of roles

| Stage | Its job | Soft or hard | Where it lives |
|---|---|---|---|
| Analyst | Says what to look for, broadly; may add a stretch the reader might not know they like **(owner)** | soft | model, from the profile and the request |
| Search | Supplies candidates, narrowed to the wanted kinds (slice 1) | hard only for what was asked | code |
| Critic (or the Librarian ranking alone) | Judges each candidate for this reader: ranks lower, with a reason, what the reader's record says they rate low; may keep a stated exception | soft, per book, explainable | model, reading data fields on each candidate |
| Presenting tool | Enforces only hard rules: constraints the reader stated, recently pitched, dismissed, read recently, series order (#300) | hard | code [V `server.py` `present_recommendations`] |

Today's placement puts the reader's dislikes in one place only: the Analyst's choice of targets.
The proposed placement keeps that and adds a check at the point a book is chosen. Doing both is the
recommendation: the Analyst's steering keeps bad kinds out of the targets, the Critic's check
catches what the search returns anyway.

### What is data and code, and what is judgement

- **Data and code:** for each candidate, the candidate tool computes the reader's record for that
  book's genres, its strongest tropes (those already returned in `tropes`) and its style tags, from
  the same reads the profile uses: books of that genre read, liked, rated low. Fields, not prose,
  so whoever ranks sees them, the Critic or the Librarian [I: the Librarian often ranks alone].
  Names and counts only, like the profile.
- **Judgement:** whether a candidate whose genre the reader rated low is still worth offering (a
  reader who rated space opera low might like a quiet first-contact novel), and the reason given.
  The Critic's instruction gains one rule: rank such a candidate below the others and say why; offer
  it only as a named exception.
- **Not allowed:** dropping a book on a rating. A Critic that ranks lower is not a search
  exclusion, and `no_unasked_exclusions` (which reads search arguments only) would not see it. But
  a Critic that silently drops every low-rated kind is the same harm by another route: the reader
  loses books they did not ask to lose, with no reason shown. So it ranks lower and says why; only
  code drops, and only for what the reader stated **(call)**.
- **When the whole pool is the low-rated kind:** the Critic already recommends fewer than three when
  fewer are sound [V `critic.md:31-34`], and the Librarian calls the Explorer when internal
  candidates are poor [V `librarian.md:36-38`]. Slice 2 adds nothing here. With slice 1 the case is
  rarer, which is one reason slice 1 comes first.

### Cost and measurement

- The Critic call already exists; this adds input tokens (a few fields per candidate), not a call
  [I: well under 1,000 tokens for ten candidates].
- It goes behind its own switch, `CHAT_READER_AWARE_CRITIC`, off by default, because the #258
  comparison now in flight measures the Analyst-side placement, and slice 1 measures supply.
- The eval's `rated_low` and `rare_kind` cases check picks against the low-rated kind already
  [V branch `evals/cases/generic.toml:289-309`]. A new count, `low_kind_picks_explained`, could
  read whether a pick of a low-rated kind carries a reason; it is optional **(call)**.
- Comparison: slice 1 on plus slice 2 on, against slice 1 on alone.

### Why complementary, not either-or

A reader-aware Critic can turn down a bad pick but cannot create a good one: for the `rare_kind`
reader today, 18 of the 30 candidates are science fiction or fantasy and 1 is history [M `08`], so
the best it could do is present the one history book and two it ranked low, or present fewer. The
genre search fixes the pool; the Critic then catches the noise left in it (*The Pioneers*, tagged
Fantasy, inside a history pool [M `09`]).

## Testing

Per `docs/testing_strategy.md` and `CLAUDE.md`: TDD, assertions on every promised side effect.

**Slice 1, unit:**
- The genre matcher: whole tag, case ignored, unknown tags reported, blank and non-text entries
  ignored, a model-sent string in place of a list handled.
- The wanted-set statement compiled with `postgresql.dialect()`: the overlap predicate is inside
  both arms' `WHERE` and before `LIMIT`; the held-back set is still applied; with no genres the SQL
  is byte-identical to today's.
- The fill: fewer wanted works than `limit` gives `limit` candidates, the filled ones marked false
  and ranked after the wanted ones; no work appears twice.
- The off switch: the tool schemas each model sees, the Analyst's instruction and `Targets` schema,
  and the search's statements are byte-identical to today's (compare against the current registry
  and prompt files).
- The profile's genre entries carry `liked` and `rated_low` computed by `rank_items`, with the
  `rare_kind` persona's books as a fixture (History first, Fantasy last among rated entries).

**Slice 1, `db_integration` (CI):** the restricted search executed on Postgres against seeded works
with overlapping genres: a work outside the wanted set never appears unless filled; a held-back
work never appears; exclusions still drop.

**Slice 2, unit:** each candidate's reader-record fields computed from fixture reads; the Critic
instruction renders the new rule only with its switch on.

## How it is measured

- **The target:** the three `rare_kind` cases (`generic-next-read-book-club-rare-kind`, the
  `ratings.toml` open request, and the hold-out case), which today fail on both sides
  [R ADR-108 residuals; V branch `evals/cases/generic.toml:289-309`, `:454-473`].
- **One eval change first, in its own PR:** the picks check only says "no science fiction or fantasy".
  A pick of a thriller would pass it. A positive check, `must_have_genres` (at least one pick in the
  wanted kind, fragments such as `history`, `biograph`, `nonfiction`), makes the case say what it
  wants **(call)**. It changes the case-set hash, so it goes in before the baseline of the
  comparison.
- **New counts:** `genres_to_search` (share of the Librarian's candidate searches that carry
  `target_genres`, like `styles_to_search`), and, on the search's result, the share of candidates
  `in_wanted_genres`. If a genre exclusion is ever added, `EXCLUSION_ARGUMENTS` in the scorers must
  gain it in the same PR, or `no_unasked_exclusions` stops seeing exclusions
  [V branch `scorers.py:49-51`].
- **Switch-on rule** (question 6): `rare_kind` cases pass in most repeats with genre search on and
  in none without; `rated_low` cases and every other code scorer not worse beyond the noise the
  paired comparison reports; cost per turn up by no more than 10%.
- **Cost:** a free first look at the three cases (the free preflight shows the profile's genres);
  then the full paired comparison, about $8.51 a side by the suite's estimate and about $3.76 a side
  at the first baseline's measured cost per step [R PR #324]; inside the $60 monthly budget.

## Order of work

| In flight | Touches | Relation |
|---|---|---|
| #258 reader-profile comparison (PR #324, about to run) | the Analyst's profile, eval cases | **Must come first.** Slice 1 depends on the profile (the `rare_kind` reader names no kind, so only the profile can supply one) and changes the profile's genre output. Building can start in parallel; nothing of slice 1 merges until the comparison has run, so its result stays readable. If the profile is not adopted, slice 1's comparison still runs with the profile switch on in both sides. |
| #182 / PR #269 conversation state (design, not approved) | who supplies exclusions; the candidate tools apply a stored list | No conflict in slice 1 (no exclusions). Slice 3 (avoided genres) waits for its answers. Both edit the search tool's argument list: whichever merges second rebases. |
| #189 / #190 provider-neutral backend | the tool registry and the Claude backend's tool definitions | A new argument flows through signatures [V `tool_registry.py`; `backends/claude_tools.py:80-92`]; the registry's drift test catches a miss. Parallel. |
| #300 series: order-matters (PR #333) | series tables, a scout, a report | Does not touch the search. Parallel. |
| #300 series: the Librarian slice (designed, not built) | `get_recommendation_candidates` gains series fields and swaps a later volume for the next; the Analyst's answer gains a field; the Critic's series rule goes [V `2026-12-23-series-and-position-design.md:1150-1182`] | Same files (`agents/candidates.py`, `agents/schemas.py`, `critic.md`), different parts. It changes the candidate tool's output and the curation after the search, not the search's ranking. Parallel; the second to merge rebases, and the eval comparison of each must not include the other's switch. |

Is the search function about to be changed by another slice? Not its ranking statements: #269
changes where exclusions come from, #300 changes what happens to candidates after the search
[I from both designs].

## Slices

1. **Slice 1 (this design's core): wanted genres restrict the search.** The `target_genres`
   argument with the wanted set inside both arms and the 20-nearest gate lifted inside it; the fill
   when short, marked; the Analyst's `genres` field and genre list; the profile's genres with liked
   and rated-low counts; all behind `CHAT_GENRE_SEARCH`. Plus the eval's `must_have_genres` and
   `genres_to_search` in a PR before it. This is the smallest change that can make the `rare_kind`
   reader's picks right, because the failure is supply and the reader names no kind.
2. **Slice 2: the reader-aware Critic** (question 8), behind its own switch.
3. **Slice 3: genres the reader asks to avoid**, after PR #269's answers.
4. **Later, each its own design:** canonical kinds (option C) if the eval shows the Analyst
   choosing tags badly; a scout-decided fiction/non-fiction fact per work, with a look at tropes on
   non-fiction (option D); cleaning the genre tags; pruning the 459 leftover fallback links
   (question 7); a work-level embedding (option E).

## Rollout

Each slice: build behind its switch, off in production; CI; the free first look; the paired
comparison on one revision; the owner reads the comparison; switching on in production is a
separate go-ahead (an environment setting, no migration, no data change). Slice 1 adds no table and
no column, so there is no migration and no rule-11 concern.

## Residual risks

- **Tag noise inside the restricted pool.** About half of the History works are novels, and some
  history books carry a fantasy or science fiction tag [M `05`, `09`]. The `rare_kind` cases can
  fail on a right pool. Slice 2 reduces this; tag cleaning or a per-work kind fixes it.
- **A history book with no History tag** is outside the restriction; the fill can bring it only
  if it ranks well unrestricted, which it did not for this reader.
- **The Librarian may drop the genres** between the Analyst and the search. Measured by
  `genres_to_search`; the cost is today's behaviour, not worse.
- **A restriction narrows discovery** for the search it is on. The Analyst may name broad genres or
  none, and a later search is unrestricted; the owner may prefer a fixed discovery share (question 1).
- **The stand-in targets are not the Analyst's.** The measured pools use trope averages, not the
  Analyst's free text; the first look is the check [I].
- **Production may differ from the 2026-12-15 template**, in counts and in fallback rows. A
  read-only count on production (pre-approved for SELECTs) before slice 1 builds would confirm the
  shape.
- **One made-up reader, three cases.** It shows the mechanism, not how often real readers meet it.

## Appendix: the measurement files

In the author's scratch folder `design-334/` (not committed; recorded here so the numbers can be
re-run): `01_genre_overview.sql`/`.out` (tags, frequencies, genres per work), `02_tag_tail.sql`/`.out`
(the tail), `03_export_works.sql` with `03_works.jsonl` (per work: genres, moods, linked tropes with
status and embedding flag), `04_analyse.py`/`.out` (kinds, overlaps, non-fiction, fallback, with the
repo's fallback predicate), `05_history_and_fallback.sql`/`.out` (History and Nonfiction works by
title), `06_fallback_detail.py`/`.out` (fallback links, collateral of a Fantasy exclusion),
`07_persona_genres.py`/`.out` (the `rare_kind` persona's genres, from its file on PR #324),
`08_trope_arm_simulation.sql`/`.out` and `09_restricted_all_tropes.sql`/`.out` (the trope arm today
and restricted). All ran on `eval_base_20261215` with `default_transaction_read_only=on`.
