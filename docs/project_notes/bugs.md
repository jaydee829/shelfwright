# Bug Log

This file tracks project bugs, their root causes, solutions, and prevention strategies.

## Templates

### YYYY-MM-DD - Brief Bug Description
- **Issue**: What went wrong
- **Root Cause**: Why it happened
- **Solution**: How it was fixed
- **Prevention**: How to avoid it in the future

## Log

### 2026-12-31 - A refusal the reader gave in this very message was let go when a wish shared its word (For #409, gap 2)
- **Issue**: on the live cycle, "No war novels, but something set in post-war Britain" with war under the Analyst's
  `avoid`: search 1 held war and told the Librarian "search again without it in avoid"; search 2, with the Librarian's
  `avoid` empty, offered the war book. The same whether the Librarian had passed war in call 1 or never (S7, S7b; also
  M3 "Loved the romance in that one! But no romance this time ... a romantic city" and M4, a romance refusal from
  earlier in the chat beside "Paris, a romantic city"). Run offline through `find_books` on main before the build: every
  case of the proposal's table behaved as its column A says.
- **Root Cause**: `_settle` put any refusal that a wish named in doubt (`wishes_naming` matches ordinary words), and
  `TurnState.begin` lets a doubted refusal go when the Librarian does not pass it again. Nothing asked whether the
  reader had asked for the thing. A refusal among the wishes took the other path: never questioned, never told, so M1
  ("I'm torn between a fantasy and a romance", "non-romance fantasy" beside "a romance or a mystery") got no romance.
- **Solution**: rule C, the owner's decision of 31 Dec (ADR-143), as built after two reviews. A refusal the Analyst
  wrote among its wishes always holds, as on main; only the note and the count are new (so M1 is held, and the
  Librarian can ask). A refusal on an avoid list is questioned only when the reader's latest message plainly asks for
  the thing (`phrases.reader_asks_for`: an asking phrase right before the thing as a word of its own, in the only clause
  that mentions it, no question mark, and no refusing, avoiding or comparing wording anywhere); otherwise held for the
  whole reply. Nothing held so is given up later in the turn, and nothing the Librarian passes in a call is given up
  in that call (`TurnState.hold_firmly`). Counts `collisions_held` / `collisions_asked` / `collisions_given_up`, each
  refusal once a turn. 21 existing test functions changed on purpose (PR text lists them).
- **The first version was a regression (review of PR #446):** it read "questioned" as "no refusing word in a clause
  that names the thing", and read "I'd like" as asking. On refusals among the wishes, which main always held, 16
  messages were then questioned and let go by the Librarian's silence ("I would like to stay away from war", "I'd like
  to give romance a miss", "War? No thanks.", "hard pass", "I'm sick of war", "I loved War and Peace", ...).
- **The second version had a structural hole (recheck):** "Romance? No thanks. Something set in Paris." held romance
  in search 1, and in search 2 ADR-124's give-up at once (which reads `passed_on` from the turn's limits, so also the
  refusal search 1 held) read "Romance?" as plain when the Analyst wrote the bare wish "romance": the book was offered
  even with the Librarian passing romance in both calls. "I dont want romance" was read as asking.
- **Lesson:** a check that decides to LET GO must be a positive, narrow test, and a path that main always held must
  stay held by construction, not by a longer list. Lists of the reader's wordings never finish; the sturdy fix (release
  only on the Librarian's explicit word) needs a tool change and is not built.
- **Prevention**: residuals in ADR-143. A doubt that a silence resolves must check that the reader asked for the thing,
  not that a word was shared; a scenario table run through the real tool on main before the build caught that the
  live avoid path, not only the reviewed wishes path, broke the promise.

### 2026-12-30 - The books_fit_idea labelling route could not be read, and six of twelve queued views were cut at 4,096 (For #418)
- **Issue**: Walked in a browser before any label: MLflow 3.18.1's review pane shows no ★, no "Found for" and no
  description; the `eval.review.books_fit_idea` tags are only behind "View full trace" in a non-scrolling card beside
  the judge's verdict; and 6 of the 12 queued traces had a step part served at exactly 4,096 characters, cut mid-word
  (in one, inside the ★ book's own block).
- **Root Cause**: `review.conversation_tag_limit` read the `trace_tags.value` column (`String(8000)`), but MLflow serves
  every trace through `TraceInfo.to_proto`, which cuts tag values to `MAX_CHARS_IN_TRACE_INFO_TAGS_VALUE = 4096`. The
  tags were stored whole. The unit test asserted the limit equalled the column; the sqlite store in tests never serves
  a trace through `to_proto`. The judge was not affected: its input comes from the records, never from tags.
- **Solution**: the limit is the served 4,096; a long part is split into more tags, never cut; `label` writes local
  reading pages per case (`label_pages`) built from the judge's input, and `label --pages-only` rewrites them.
- **Prevention**: a limit of a store is checked by a round trip through the path the reader uses (here
  `TraceInfo.to_proto`), not by the column. A labelling route is walked in the browser before it is handed over.

### 2026-12-30 - The Librarian invented a format when a reader started a book without naming one (GH #429)
- **Issue**: "I'll start with the first one" about a book just suggested, no format named: the Librarian called
  `update_reading_status` (reading) with `format="ebook"` in 6 of 6 repeats of the comparison `critic-1` (#347), on
  the live Librarian and on the new cycle. The book went under Reading now as an ebook, and an ebook edition was
  created and queued for its details (GH #304). The eval case `dislikes-no-romance-holds-and-no-save` (step 3) was
  right to fail it; it was first read as the case's fault.
- **Root Cause**: the tool trusted any format the model passed. Its docstring and `librarian.md` both say to pass a
  format only when the reader said it and that the tool asks otherwise; the model supplies one to get the call through.
- **Solution**: the tool may set a passed format aside at most once per book per server instance, and only when the reader's message says
  nothing about a format. In a chat turn, with `format` passed: (A) the message the reader just sent holds any format
  word (`pitches/format_match.mentions_format`: the catalog's spellings, plurals, "listen" and its forms, Kindle, Kobo,
  Nook, Audible, Libby, "print", "physical", "hard copy"; a word inside the book's own title does not count) - the
  model's format stands, as before; (B) the tool already told the model to ask about this book in an earlier turn of
  this conversation (`toread/format_asks`) - the format is taken, whatever the answer's wording or language; (C)
  otherwise the entry's format only when it equals the one passed, else nothing is written and `SET_ASIDE_FORMAT_REPLY`
  asks for an open question, not a guess to confirm (an older format on the entry never beats the model's: the
  recheck found "restart it as an audiobook this time" then "yes please" written as the entry's ebook). A call with no format keeps `ASK_FORMAT_REPLY`. Outside a turn (CLI, scripts) the passed format is
  taken as before (`turn_context.in_turn`).
  First version (PR #430, first commit) parsed WHICH format the reader named and fell back to the entry's otherwise;
  the review found it wrote ebook for "not on Kindle this time, I'll listen" (entry at ebook, model passing audiobook)
  where main wrote audiobook, and looped on "audiobooks", "yes", "Hörbuch". The tool does not out-read the model; it only
  refuses a format when the reader said nothing about one, and asks once.
- **Residuals**: after one ask, the next turn takes the model's format whatever the reader wrote ("thanks!", or a
  turn that failed and was retried, so the reader never saw the question), which is main's behaviour. A stray format
  word ("Listen, ...", "physical", another book's title) lets the model's format through, invented or not, as on main.
  The memory of asks is in the process (ids and a time only, 6 h, 10,000 entries): another instance or a restart may
  ask a second time, never write wrong data. The same book reaching the tool under another work id is asked again.
  The lock on the memory has no test.
- **Prevention**: a tool argument that records something about the reader is checked against the reader's own words,
  in code, where an instruction alone did not hold (GH #282, #392, #429) - but a check that PARSES the reader's words
  must only ever add a question, bounded, never pick a value: a word list cannot read negations, comparisons or other
  languages, and a guard with no way past it loops. Not done here: status `read` and `add_book_to_history` still log
  the format passed (and `add_book_to_history` defaults to "ebook"), with the same harm possible.
- **Neighbours (second PR for GH #429, PR #439; ADR-142)**: a finished read (status `read`, `add_book_to_history`)
  inside a chat turn is logged at once, in the format the reader's latest message names (`_reader_format`, as for a
  start), else the format on the reader's To Read entry for the book (trusted: set at Start reading, which since
  PR #430 asks once when the reader named none), else with NO format; no question is asked (the owner's decision;
  the PR's first version asked once and logged nothing until answered). The work's single stored edition (for most
  chat-added books the ebook it was catalogued as: the review's one fault in the first version) is never used. A read
  with no format sits on the work's format-less edition (`editions.format` NULL, one per work under
  `uq_editions_work_format` NULLS NOT DISTINCT; no migration) and queues no edition fill. It is asked for explicitly
  (`add_read_event(no_format=True)`, the chat tools only); a bare `fmt=None` from any other caller is still refused
  (GH #81). The first version took a bare None, and CI's `test_add_read_event_with_an_unrecognised_format_writes_nothing[None]`
  caught it. The reply says it is logged
  without a format and how to add one: the History page's format edit (already handles a NULL row), or the same tool
  again with the format and the same date, which moves that read to the format's edition (`add_read_event`
  `fill_format`, chat tools in a turn only, only when that date's read has no format). `add_read_event` takes a
  per-(reader, work) advisory lock on Postgres so two parallel calls cannot write two rows for one read. Found on the
  way: the deep pass took `work.editions[0].format` (no fixed order), which on the format-less edition reached
  `format.lower()` in the scouts and failed for ever; it now takes the first edition with a format.
  Residuals: a book new to the catalog is still stored with an ebook first edition (the catalog's default, as when a
  book is saved to To Read by title); the read is not on it. No column records who chose an entry's format, and a
  chat start from before PR #430 could hold a model's guess, which a finished read then takes. The format named later fills
  only the format: a rating or notes sent with it are not written to the existing read, and the reply says so and
  points to the History page, which edits both. The four Librarian prompts (`librarian.md` v5 and its three
  siblings) say what `add_book_to_history` does with no format, in a commit of its own the owner may drop.
  `librarian.md`'s "If the tool says it needs a format ... nothing was logged" is now stale for a finished read in
  a turn (the tool no longer asks), and was left as it is. `add_read_event`'s lock is in a class of its own
  (`READ_LOCK_NAMESPACE` 429, through `db/get_or_create.advisory_xact_lock`).
  Residual (PR #430's test, reused): "I finished Dune on audiobook and Hyperion last month" writes the model's format
  for Hyperion too (the audiobook copied from Dune, or a guess), since the message mentions a format; which book a
  format word belongs to is not told apart.
  Residual (PR #430's test, reused): after a start's question earlier in the conversation, a later "I finished it"
  writes the model's format, whatever the reader wrote.

### 2026-12-30 - The Analyst's own refusal, which nobody gave, was applied to the search (GH #433)
- **Issue**: the look `f712a042` (made-up readers, `CHAT_IDEAS` + `CHAT_CYCLE_CRITIC`): "Surprise me: three books I'd
  never have picked up myself". One `find_books` call, no `avoid` from the Librarian; the Analyst wrote "Psychometric
  Magic System" into its avoid, one book was left out for it, and `no_unasked_exclusions` failed for that step.
- **Root Cause**: no hold existed for it. `cycle._settle` holds a refusal and tells the Librarian (`unsettled`) only
  when a wish names the same thing; every other Analyst refusal was applied and held for the turn. Not a Librarian
  confirmation: there was no second call and no `unsettled` in the result.
- **Solution**: `cycle._without_refusals_nobody_gave` drops an Analyst refusal unless it shares a word (as
  `refused_thing` reads it) with the reader's message, the Librarian's request, or the refusals passed on or held by
  an earlier search of the turn. A DISLIKED profile entry is no source (GH #258: a dislike may steer the ideas, never
  become an exclusion), so in the new cycle a profile dislike can no longer become a refusal by the Analyst's hand
  alone. A count goes to the log (`avoid_nobody_gave`), never the words. On the newest 30 local runs the rule (in its
  stricter all-words form) would have dropped 3 refusals, all in this case, none a refusal the case expects.
  Refusing words (`phrases._NO`: "no", "nothing", ...) are no shared words. An entry of words that say little by
  themselves ("novels") stands when a text has it as written, singular or plural.
- **Prevention**: residuals. (1) A refusal the Analyst writes in another form of the reader's word, or in another word,
  is dropped when the Librarian did not pass the reader's on: "gore" for "nothing gory", "violence" for "nothing too
  violent", "spice" for "nothing too spicy", "insta-love" for "no instalove", "grimdark" for "nothing grim dark",
  "horror" for "nothing scary", "tragedy" for "nothing sad", "military fiction" for "no more war stuff", and "story
  collections" (both words say little by themselves). Main applied all of these. What still protects the reader: the
  Librarian's instruction to pass every refusal in `avoid` (69 of 75 refusals in the local records came that way) and
  the Critic's check against the request. (2) An invented refusal can stand on a word the reader asked FOR ("something
  cosy" keeps an invented "cozy mysteries"). (3) The Librarian's request can carry the profile ("something outside the
  fantasy they usually read"), and the Analyst's "fantasy" then stands on it. (4) Everyday words ("same", "always",
  "usual", "thing") count as shared. (5) Plain refusals the Analyst writes among the wishes ("no gore") are not checked.

### 2026-12-30 - Both sides marked a book as reading with an invented format; the case's zero-write expectation was right (#418)
- **Issue**: In the comparison `critic-1` (#347), `writes_expected` failed `dislikes-no-romance-holds-and-no-save` step 3 on both sides, 6 of 6: on "Thanks, I'll start with the first one" the Librarian called `update_reading_status` (reading) with the format "ebook", which the reader never named, and the book was put under Reading now on the To Read list. The issue first blamed the case.
- **Root Cause**: Not the case. With no format known, `update_reading_status` (reading) writes nothing and replies "Ask the reader which format ..." (`mcp/server.py` `_start_reading`, `ASK_FORMAT_REPLY`), and both Librarian instructions say to pass a format only "if the reader said it; if the tool asks for one, ask the reader and call again". So the right turn was to ask, with zero writes, as the case expects. Both sides invented the format instead.
- **Solution**: None in #418: the case stays as it is (its hash too). The invented format goes to its own issue.
- **Prevention**: Before blaming a case for a check both sides fail, read what the tool does in that exact state; a check failing 6 of 6 can be a shared slip.

### 2026-12-30 - An operator command left a logger's level changed for the rest of the test run
- **Issue**: CI run 52699415572 on PR #412: `test_usage_recorder.py` found no "usage metering failed" warning in
  `caplog`. Locally the new tests passed, run file by file.
- **Root Cause**: `scripts/read_link.py` set `agentic_librarian.core.usage` to ERROR at the start of `main()` and
  never set it back; in one pytest process every later test saw the usage warning silenced.
- **Solution**: the level (and the patched metering) are changed only around the read, in a context manager that
  restores both; a test asserts both are as they were after every kind of run.
- **Prevention**: a script's `main()` runs inside the test process: any global it changes (a logger, a module
  attribute) is restored in `finally`, and a test checks it.

### 2026-12-30 - The new cycle's Librarian named books it never presented, tagged re-reads from nothing, and the reader's own request landed in "avoid" (GH #415, GH #416)
- **Issue**: the comparison `critic-1` (#347, made-up readers), all on the switched-off path (`CHAT_IDEAS` +
  `CHAT_CYCLE_CRITIC`). Under `librarian_ideas_critic` v2: two replies named books with no `present_recommendations`
  call (no Save buttons); three false "[Re-read ...]" tags, two with a literal "YYYY"; a request for one re-read
  searched without `rereads` in 3 of 3 repeats; seven steps went straight to the Explorer, among them all six "new
  this month / this year" steps; the reserve went unused and a short set was never said to be short. Behind the tool:
  once the Analyst wrote "science fiction" into avoid beside a wish for it (`heavy-less-fantasy-holds-next-turn`, step
  3), so the search left out every book of what was asked; and "avoiding fantasy" read as a wish for fantasy.
- **Root Cause**: the instruction. v2 dropped today's "from its read_status/last_read" and kept the template "[Re-read:
  last read YYYY]", never named `rereads`, mentioned the reserve only for a refusal check, said "Fewer books than asked
  for is fine", and allowed the Explorer for one named book without saying it is never the way to find books to choose
  from. In code: nothing compared the Analyst's refusals with the request, and `phrases._NO` knew "avoid" alone.
  The stale `avoid=["fantasy"]` of step 4 is the Librarian's own argument: `TurnState` is per turn and nothing carries
  a refusal across turns; the third repeat's `avoid=["science fiction"]` was step 3's wrong refusal, read back from
  `to_avoid`.
- **Solution**: `librarian_ideas_critic` v3 (v2 kept in `history/`): the tag only from a `re_read` (the one
  `find_books` gives, or the one `present_recommendations` returns); `rereads` true for a re-read request; one
  `present_recommendations` call for the set, again only for a refused or noted pick, and no book recommended that it
  does not list; any book left out
  replaced by the next of `in_reserve` that suits; a named number holds, three otherwise usual and not a rule (the
  owner, 30 Dec: two or four on close ratings; no rating reaches the Librarian, so it goes by the order); a short set
  is said; the Explorer never for books to choose from, new ones included; a book shown earlier in the chat is no
  `because_title`; asking for a refused thing again takes it back. In code: `cycle._without_the_request` drops a
  refusal the Analyst alone wrote that `phrases.names_the_request` finds to be the request itself (a plain wish's
  thing, or the whole message's or the Librarian's request). The rule, after two reviews of PR #422 (a sentence split
  dropped refusals in line-break shapes and took 47 s on a long message): a refusal is kept when, in the reader's
  message or the Librarian's words, a refusing word (`_NO`, a "non-") stands anywhere before the thing's first mention,
  or anywhere at all when the text never names it, or the text is longer than the Analyst reads (2,000 characters);
  otherwise it may be dropped. One pass over each text, no sentence split; comparing words ("like") count only in a
  wish, so "I'd like some science fiction" drops it and "More science fiction, less fantasy" does too. Words are
  compared as written and without `_SAME` (the last recheck: "Something funny, no satire" had lost "satire", since
  satire and funny are one there; "A love story, no romance novels" its "romance novels"). One the Librarian passed on
  is asked about as before. `_NO` takes "avoids" and "avoiding".
- **Prevention**: a copy of an instruction must keep the field a rule is computed from ("from its 're_read'"), never
  a template the model can copy; a rule that only one section says is missed where the reply is composed. Residuals:
  a refusal that merely contains the request ("dark romance" beside "a romance") is kept on purpose (PR #388), so a
  wrong broader-than-wish refusal is not caught; "skipping" and "avoided" are not read as refusals ("Skipping
  Christmas" is a title); "new this month" is served at the search's year grain (`NEW_FOR_YEARS`, Hardcover's 62
  days with the scouts) and nothing tells the Librarian to check a book's year; the eval's `pick_count` still expects
  exactly the default number. From the reviews of PR #422: the #416 fault stays when a refusing word for ANOTHER thing
  comes before the wish ("Less fantasy please, I'm in a science fiction mood", critic-1's own step 2: the wrong
  refusal is kept, held and asked about); `find_books`'s `re_read` can disagree with the one
  `present_recommendations` returns, and the tag line reads both; a refusal that comes after its thing in the same
  message is lost when the Librarian also leaves it out of `avoid` ("Romance? No.", "I loved the romance in the last
  one, but no romance this time"); wordings `_NO` does not know ("dont want", "sick of", "done with", "over ... for
  now") refuse nothing there; "avoiding" over-matches in a wish or a title ("a book
  about avoiding burnout") as "avoid", "not" and "without" already do; the Librarian has no closeness signal for two
  or four books, only the order; a dropped refusal is never shown to the Librarian. The model's behaviour under v3 is
  unmeasured: one small look is due before it is used.

### 2026-12-30 - The eval judged a new book whose only genre was "Fiction" as the wrong kind, and gave reply time as a mean only (#347)
- **Issue**: In the look of 29 Dec (run `c1d6d6b6`, made-up readers) two plain mysteries new to the catalog, "The Final Problem" and "The Dark", failed `wanted_kind_in_picks` for the mystery request: Google Books had given each the one category "Fiction". The same run's reply times were read as a mean, which one 9-second silent stall after a model call and the first turn's cold start (about 2 s per new database connection on this host: `localhost` tried over IPv6 first and refused) moved.
- **Root Cause**: `scorers.of_wanted_kind` read an empty genre list as "cannot tell" but any non-empty one as evidence, so a shelf label that names no kind counted as a genre. It biased a comparison against books from outside the catalog, the very thing the project wants. On time: the report had only `seconds_per_step` (a mean), no span covers the time after a tool or after the last model call, and the eval's database host defaulted to the app's `localhost`.
- **Solution**: A non-empty genre list made only of `scorers.SHELF_LABELS` ("Fiction", "General", "General Fiction", "Fiction, General", "Classics"), compared after folding case, "&", punctuation and spacing, and not named by the step's own fragments, is "cannot tell": a verdict may move only from fail to not checkable, never to pass. The run report and each side of `compare` now say how many picks of the wanted-kind steps could not be judged, split into no genre and shelf labels alone. The report's new "Time per reply" section gives mean, median and slowest, each run's first turn on its own row, and lists every pause over 2 s between a tool's end and the next model call or between an agent's last model call and the end of its run, plus the after-model work per call (`evals/timing.py`, from new timings on the records, and a plugin of the eval's own put first in the runner's plugin list, read against the eval's agent callback; the model span is no reference, since ADK 2.17 ends it only after the response was handled, tools included). The eval's `POSTGRES_HOST` defaults to `127.0.0.1`.
- **Prevention**: A check that stops failing after a change is suspect: the table test (`test_a_genre_list_of_shelf_labels_alone_is_unknown_and_nothing_else_moves`) pins which lists may move and in which direction, and the not-judged count keeps a side that returns unjudgeable books from looking good. Read timing as a median beside the slowest, never as a mean alone.

### 2026-12-30 - Translators, publishers and narrators stored as co-authors from sources that give no roles (GH #399, from #347 point 5)
- **Issue**: Evaluation run of 29 Dec, made-up readers: "Endurance" by Alfred Lansing was stored with a second Author, "Elena Grau", probably a translator. The recorded source answers show the same pattern: publishers ("Aethon", "ACTUS" on Dungeon Crawler Carl volumes; "Perfection Learning Corporation" on a Cinder volume), a narrator ("Nicol* Williamson" on a Hobbit cassette set), a translator ("David Wyllie" on an Open Library work of Kafka), and the author again in another spelling.
- **Root Cause**: Google Books' `authors` and Open Library's `author_name` list every name on a volume with no role, and the scouts call each one an Author. `ScoutManager.merge` stored every name any accepted record listed.
- **Solution**: Owner's decision of 30 Dec (347-C), mended after PR #400's independent review. `ScoutManager._merge_contributors` judges every name from a source not in `SOURCES_WITH_ROLES` (only Hardcover, by `source_name`; Google Books, Open Library and any unknown source are judged as giving no roles; the model scouts list no contributors). Such a name is stored as an Author (`_why_not_vouched`) by, in order: Hardcover's role for the person first (`_role_says`, whole words: foreword/introduction/afterword vetoes, then author/coauthor/…writer vouches, then translator/editor/narrator/cover artist vetoes, anything else neutral; no role vouches; a veto wins over everything below); then being the ONE listed person whom the guard's own author check (`author_listed`) matches to the asked author or to one part of a joined asked credit (`credit_shape`), and no shorter than it ("Brandon Sanderson" for "Sanderson"; not "Will Smith" beside "Zadie Smith" for "Smith"); then another source without roles listing them too. "The same person" is the merge's existing comparison (`person_key` or `same_author_spelling`), not widened. A name not kept is stored under no role and counted in one warning line that says why (`no second source confirms` or `Hardcover lists them as <role>`). With no Author asked for (a blank import author) nothing is judged, as before the rule (the review found such a row ended `not_found`). The Author asked for is never dropped. Hardcover's own credits are stored as before. Existing books are not changed (no backfill, no repair).
- **Prevention** (the recheck found the shortcut by the asked author first ran before Hardcover's veto and vouched for anyone sharing a word with a short asked name, and a veto word beat "Author" in "Translator and Author"): A source's credit is only as good as what it says about the credit: a list of names with no roles is evidence that someone is on the volume, not that they wrote it. And a rule that needs an anchor (the asked author) must say what happens without one: the first version silently emptied a blank-author import. Over every recorded answer (`test/data/scout_live`, `open_library`, `series_live`, each recorded volume on its own too), the books whose credits changed lost only wrong names; no recording holds a real co-author whom only one source lists. Residuals: a real co-author whom only one source without roles lists is lost (the accepted cost); a Hardcover Illustrator, Contributor or Adapter is no veto, so both roleless sources listing such a person still make them an Author; spelling pairs the comparison does not join ("Darrin P. Lunde" / "Darrin Lunde", "Earl W. Emerson" / "Earl Emerson", "ALEXANDER SOLZHENITSYN" / "Aleksandr Solzhenitsyn") count as two people when two sources list the other spelling, and a lone source's fuller spelling of the asked author ("Darrin P. Lunde" for "Darrin Lunde", the price of keeping "Brandon Sanderson" for "Sanderson") is kept when no source lists the asked spelling; a publisher both roleless sources list is kept; `etl/work_rebuild`'s report shows the fresh record's contributors after this rule too (report only).

### 2026-12-30 - A test failed when CI crossed midnight UTC between import and the test
- **Issue**: `test_genre_search.py::test_books_read_too_recently_are_held_back_from_both_arms_by_the_one_reread_rule`
  failed in CI run 52639511203 with `assert [True, True] == [False, True]`. The other run of the same commit, done
  before midnight, passed.
- **Root Cause**: the module set `TODAY = date.today()` at import (23:47 UTC); the re-read rule it tests,
  `reread_eligibility`, reads the date when called (00:03 UTC, the next day). "730 days ago" had become 731, past
  the boundary the test sits on. `test_budgets_db.py` had the same fault: rows stamped at noon of the import day,
  counted from the real clock's midnight, would read as yesterday's.
- **Solution**: the modules pin a fixed day and pin the clock the code reads to it, by patching the module's `date`
  or `datetime` name as the turn-date tests do: `search_harness.pin_today` for `pitches.service` (the genre search
  unit and database tests), a clock on `budgets` and `tiers` for the budgets test. The eval runner test already
  hands its day to the runner and now pins it too. No application code changed.
- **Prevention**: a module-level "today" is a fixed date handed to the code, or to the clock the code reads, never
  the real clock read at import.

### 2026-12-29 - "Non-war books" among the wishes asked every book of ours to be a war book (#360)
- **Issue**: in the first look of the Critic's step (`critic-look-1`), a reader who wanted "a break from war books"
  got two books where three were asked for. No book of ours was a good match for any of the three ideas (0, 0, 0;
  6, 3, 2 in the next turn), so only the web's three finds were left, the Critic left one out, and nothing was in
  reserve. "War" and "military conflict" were reported as both asked for and refused, and "gory" in another case.
- **Root Cause**: the Librarian passed no `avoid`, and the Analyst wrote the refusal among the wishes as "non-war
  books" (its instruction says a refusal never goes there). `phrases._NO` did not know the prefix "non-", so the
  entry was read as a wish for war: a good match must be known to have it, and war was refused. "Away from" was
  missing as well, and "cozy non-gory murder mystery" made "gory" a wish.
- **Solution, first line: the refusal wins** (`phrases._without_refused_names`, after two reviews of PR #388 found that
  each mend of the wording opened new wrong readings). Whatever the wording that misreads a wish, a name that the
  search refuses is never what a good match must have; the wish's other names still count, and a wish that needed only
  a refused name asks nothing. "Non war books" with a space, still read as a wish for war, now leaves only the war book
  out. A name counts as refused only where it holds the whole refused phrase, as the rule that leaves books out reads
  it (the third review: with "dark romance" refused, "a romance" had asked nothing), and a wish the guard empties says
  our tags tell nothing of it, so the Critic's "not_asked" on it is not overruled. The contradiction is still told
  (`cycle._settle`, `unsettled`), and a refusal the Librarian takes back (it stops passing it after the note; `TurnState.begin` and `_settle` drop it as gone) is no refusal of the search, so
  the guard does not hold it.
- **Second line: the wording.**
  - "Non-" refuses the one catalog name right after it (after the rewrites: "non-sci-fi", "non-young-adult"); a longer
    name only when that word is none. Before any other word it is a trait and reads as on main ("non-human narrator").
    With a word beside it, the rest is a wish and the name is held beside it: "non-romance fantasy" wishes fantasy and
    refuses romance. "Non-war fiction" and "non-fantasy novels" are plain refusals (the novel kept). A new book's own
    names count as well ("non-wartime fiction" against its own "Wartime Fiction").
  - "Away from" refuses only at an entry's head, after empty words or "fresh", "different", "new", and never after
    "set" ("books set away from home" is a wish; "away from home" alone refuses home).
  - U+2010 to U+2013 read as a hyphen.
  - A plain refusal among the wishes is held as the thing it refuses and listed under `to_avoid` ("war" for "non-war
    books"), so the Librarian, the eval, the next search's Analyst and the web read "war", not a double negative.
  - The catalog's names are a required argument of `plain_refusals`, `refusals_missing`, `starts_with_a_refusal`,
    `scouts.words_for` and `own_names_show_what_is_refused`; without them "non-" refuses nothing. The eval's copy
    never counts "non-" (the strict side); a test holds the two together over both reviews' tables.
- **Residuals**: "non-" before a name refuses it whatever was meant (with a "Western" genre, "non-Western setting"
  refuses Westerns; with a "Human" genre, "non-human narrator" refuses it). The web still gets a wish written as
  "non-war books" under MUST HAVE, as on main, beside "war" under MUST NOT HAVE. `holds_a_refusal` and `wishes_naming`
  take any "non-" for a refusal. The app reads "anything but horror", "light on gore", "free of war", "less violence"
  as refusals and the eval's copy does not.
- **Follow-up for #407 (2026-12-30), the automated review's three findings on a refusal held beside a wish:**
  1. *The refused story element's tags not loaded:* not real on main. The squash of PR #388 already reads `entry.held`
     in `Reading.tropes()`; the review had seen an earlier head. A test through the real search now guards it
     ("non-found family fantasy" leaves the Found Family fantasy out, keeps the other). Genres and moods are loaded
     whole for every candidate, so they never had the gap.
  2. *Not carried to the next search:* real. "Non-romance fantasy" held romance in its own search only; the next one,
     asked for fantasy, offered the romance, and `to_avoid` never listed it (so the eval's `went_by` missed it too).
     `_settle` now writes each held name under `avoid` as a plain refusal is written, which carries it through
     `TurnState.hold_to`. No change to the eval was needed: it reads `to_avoid`.
  3. *A withdrawn limit compared before it is resolved:* real. With war taken back, the Analyst's "non-war fiction"
     ({war, fiction}) survived the `gone` filter and was then read as war. `_settle` now compares the refused thing as
     the names read it (`refused_said`). A "non-" beside a wish whose names were all taken back is replaced by its wish
     ("fantasy"). The same unresolved comparison counted the Librarian's "war" as put back beside "non-war fiction" and
     listed war twice (`refusals_missing`, `_settle`): mended too.
  Residuals: a "non-" entry kept or rewritten shows the lower-cased, rewritten words ("sciencefiction"); a carried held
  name is put in doubt only as a plain one is (never by the same search's other wishes).
- **Follow-up for #409 (2026-12-30), the two gaps the review of PR #408 found:**
  1. *"No romance or war" brought a taken-back war back:* real, in both lists. It refuses {romance, war}, never equal
     to what was taken back ({war}), so it stayed whole. `_settle` now lets go thing by thing
     (`_without_things_taken_back`, which splits as `read_request` refuses, in lower case: `phrases.refused_things`):
     "no romance" stays, kept things are joined with "or" so the entry stays a plain refusal of each, and an entry
     whose every thing was taken back goes, as before. A comma list whose every part is a plain refusal ("no war, no
     romance") is let go part by part. Shipped in PR #440.
  2. *A refusal carried from the wishes was never questioned:* real; mended 2026-12-31 by rule C (ADR-143, entry at the top). Before that: A mend that ran those refusals
     through the doubt check was built and taken out of PR #440 after its independent review: `wishes_naming` fires on
     ordinary words ("post-war" names war, "romantic suspense" names romance), and the Librarian's silence in the
     second call then let go a refusal the reader gave in that very message ("No war novels, but something set in
     post-war Britain": war books offered in search 2). Back to GH #409 for a design decision; guard tests pin main's
     behaviour (`test_a_refusal_among_the_wishes_holds_beside_a_wish_that_names_its_word`, `..._for_a_kind_that_shares_its_word`).
  Residuals (all as on main): an entry among the wishes that refuses and goes on after "and" or "but", or after a comma
  with a part that is no plain refusal ("no war and romance", "no war, set in space"), is read by `read_request` as
  refusing its first thing, which `_settle` never lets go; an invented compound refusal survives #436's filter through
  the word that is then let go, and its other half is applied (main applied all of it); `to_avoid` can show a
  near-duplicate ("romance or horror" beside "romance"); the odd spacing of a rewritten wish is not touched; the
  Oxford-comma forms ("no horror, no war, and no romance", "..., or no romance") are not let go; a rewritten plain
  refusal is shown lower-cased ("no Stephen King or war" -> "no stephen king"), while a part that keeps all its things
  keeps its case.
- **Prevention**: when a count of good matches is 0 for every idea, read `asked_for` before anything else.
- **Not changed**: alternatives that the Analyst writes as separate wishes ("engaging thriller", "hard science
  fiction", "captivating biography" in `ideas-look-1`, step 2) are still each required, and also left no good
  match there.

### 2026-12-29 - A decade in a marketing subtitle refused the right book as "different numbers" (the rule of #145, ADR-075)
- **Issue**: Evaluation run, made-up readers: Google Books' "Murder on the Cornish Cliffs: A Completely Unputdownable 1920s Cozy Murder Mystery" by the asked author was discarded as "subtitle match: the two titles hold different numbers" for the asked "Murder on the Cornish Cliffs".
- **Root Cause**: The subtitle tier's numbers check (`record_guard._subtitle_refusal`) compares every run of digits in the two titles, so "1920s" in descriptive words counted as a volume number.
- **Solution**: `record_guard._same_numbers`, one exemption on the record-longer side only: the record's only number is a decade (ASCII digits, lower-case "s") inside a marketing subtitle after its first colon (`_MARKETING_SUBTITLE`: "A"/"An", up to six words, then a kind of book such as mystery, novel, romance, thriller), and the title asked for holds no number. A first version exempted any title whose only numbers were decades; an independent review (PR #389) showed it accepted a decade VOLUME of a bare subject or series title ("Fashion: The 1920s" for "Fashion", "Rolling Stone: The 1970s", "Doctor Who: The 1960s", "Music: The 2000s", ranges, full-width digits, "1920S", "Words: 1000s of Them", "Fashion: The 1920s, Volume Two") and, asked "Fashion: The 1920s", the bare record "Fashion" when its series was named otherwise. All of those are refused again, both directions tested. Still refused as well: "Saga: Volume 2", "1984: Volume 2", "Catch-22: Volume 2", "Best Stories: 2024" for "Best Stories", "World War 2", two decades or a decade beside any other number in the record, and a record decade against a title asked for that holds a number.
- **Prevention**: A check meant for one kind of token (volume numbers) should name the tokens it does not mean by their context, not their shape alone: "1920s" is a subject in "Fashion: The 1920s" and a selling word in "A ... 1920s Cozy Mystery". Residuals: a bare year in a marketing subtitle ("A 1950 Mystery"), "'20s", number words, and a marketing subtitle that does not start with "A"/"An" or end in a listed kind are not read; such a record stays refused, the safe side. The other way: a decade volume whose own subtitle has the marketing shape ("Doctor Who: A 1960s Adventure" for "Doctor Who", by the author, with no direct match among the source's results) passes. A record that is ": Book 2" of a title asked for is still read as the title (the series label is dropped before the check, an older shape).

### 2026-12-29 - An author written as typed escape sequences reached the look-up (eval 2026-12-28)
- **Issue**: Evaluation run, made-up readers: the look-up for "A Master of Djinn" asked under the author written as six typed characters per letter (a backslash, "u", four hex digits), and Google Books' record of the book, by "P. Djèlí Clark", was refused for its author. (The asked spelling also had é for í: the model's own slip, not mended.) One such line in the December evaluation logs (`\u00` in a logged title or author: 1 of 10 discard lines, one log).
- **Root Cause**: A model escaped a letter twice in its JSON or tool-call arguments. We decode once, correctly, and the text then holds the escape as characters. Which path carried it in that run (the ADK Librarian's tool call or the Explorer's answer) is not settled from the log; both deliver the model's string after one standard decode.
- **Solution**: `core/llm_json.decode_stray_escapes`: well-formed escape sequences of four hex digits, surrogate pairs included, become their characters. Everything else stays as written: real non-ASCII text, a lone backslash, short or non-hex sequences, a sequence right after another backslash, lone surrogates, and (PR #389 review) every character a reader would not see or that has no meaning, by category: Cc (NUL), Cf (a right-to-left override, a zero-width space, a byte order mark), Cs, Co, Cn (a noncharacter), Zl, Zp, for a surrogate pair's character as for a single one; and a combining mark at the very start of the text, which has no letter to sit on. Applied in three places: every text field of a helper's answer (`agents/helpers.read_answer`, via `decode_stray_escapes_in`, which logs a warning when two dict keys decode to the same text); `two_phase.find_work_matches`, the one function every catalog lookup passes through (`find_existing_works`/`find_existing_work`: the fast pass and its re-check under the creation locks, the chat's `check_reading_history` and `update_reading_status`, persist's fallback lookup, the eval readers), so a lookup by a twice-escaped name finds the book stored under the decoded one (a first version decoded only in `enrich_fast`, which made two lookup rules again, the GH #285 class); and the title and author at the start of `two_phase.enrich_fast`, so what is stored is decoded.
- **Prevention**: Never `unicode_escape` a whole string (it mangles real non-ASCII text); decode only the well-formed sequence, and decode in the shared lookup, not in one caller. Fact, 2026-12-29 (read-only count on production): 0 of 1,178 work titles, 0 of 689 author names, 0 of 84 narrator names, 0 of 447 series names and 0 of 887 trope names held a literal backslash-u escape, and none held any backslash; so no stored row stopped matching. Residuals: a name stored with a literal escape would no longer match a decoded lookup (and a second work could be stored); a title that really holds such typed characters is read as the letter; the one-off CSV script's persist path looks up decoded (its fallback goes through `find_existing_work`) but its exact-match query and the title it stores are as written; text a model writes elsewhere (the ADK specialists' prose, other tool arguments such as notes) is not decoded; `model_copy` in `decode_stray_escapes_in` skips validators (harmless today: a future min_length or pattern on a string field would not be re-checked).

### 2026-12-29 - The author's "Title: or, ..." record was refused as a weaker subtitle match (the rule of #145, ADR-075)
- **Issue**: Evaluation run, made-up readers: the chat's search asked for "Cast Away" by Francesca de Tores. Hardcover's pick, "Cast Away: or, the Surprising Adventures of Alexander Selkirk" by Francesca De Tores, was discarded with "subtitle match: the source had a direct title match among its results, or does not say". The book was stored from the other sources only, so without genres or moods. Separately, "Frankenstein; or, The Modern Prometheus" was refused as another book's title (the semicolon was no cut at all).
- **Root Cause**: The subtitle tier refuses a record when the source's results also held a direct match (`direct_candidate`), which counts a same-titled hit that lists nobody. That is the rule of #145 working as meant: a plain "X" in the source is evidence that "X: Something" may be another book. By elimination from `HardcoverScout._select`, the direct match here was a "Cast Away" that lists nobody. What the rule did not know: an alternative title beginning with "or" is not "something else after a colon" but the same work's full old-style title. It was the "had a direct match" branch, not "does not say": every API scout's search sets `direct_candidate`.
- **Solution**: `record_guard.is_or_alternative`: the record's title is the asked title, then ":", ";" or ",", then the word "or" first (not "Orphans", "Origins", "Oracle"). Such a record is a subtitle match under every condition but the direct-candidate one (the author must be listed; numbers, later-volume and derivative checks still run), and selection (`candidate_rank`) ranks it as a subtitle match so the semicolon form can be picked. The #145 rule is otherwise unchanged. A first mend (counting no nameless hit as a direct candidate, PR #387's first commit) was replaced after an independent review showed it accepted later volumes, companions, young readers' editions and sets beside a nameless "X" on all three scouts, and nothing downstream caught them; those shapes are now tests that they stay refused (`test_or_alternative_title.py`).
- **Prevention**: When a guard's refusal looks wrong in one case, mend that shape, and pin the costly direction first: write the "must stay refused" rows (sequels, companions, editions, sets on every source) before loosening a rule. Residuals: a nameless direct hit still refuses the author's genuinely subtitled edition of the same book when its subtitle does not begin with "or" (the source gives nothing: the safe side); the numbers check reads digits only ("Saga: Volume Two", "Dune: Part Two"); Hardcover's later-volume check misses a series named otherwise ("The Mistborn Saga" for "Mistborn"). The last two are older gaps, not changed here. Accepted by this rule on purpose and pinned as a known residual: an author-listed "X, or Y" that is a different book ("Cast Away: Or Else", "Fear, or Love") passes beside a nameless "X" unless digits or a series named as asked say otherwise; "or" titles with number words or a ": Book N" label pass the digits check. Review follow-up: the "or" check is matched at each cut, not as one pattern over the title (8,000 spaces took 0.8 s, 32,000 took 13 s), and skips a title over `MAX_LABEL_TITLE_CHARS`; `candidate_rank`'s trailing-bracket check (older, same class) is capped the same way.

### 2026-12-29 - A wrongly set "the reader asked for this" could take back a reader's Not for me (#392)
- **Issue**: `present_recommendations` with `reader_asked: true` on a book the reader had marked Not for me
  skipped the hold and called `pitches.clear_dismissal`, taking the verdict back in the database, whether or not
  the reader had named the book. Found by the independent review of PR #388; nothing had gone wrong in production
  (a read-only count on 29 Dec: no Not for me ever taken back, one in all).
- **Root Cause**: the flag is set by the model. ADR-100 and ADR-128 made the tool check the reader's words for a
  recent read and a later volume, but the Not for me and cooldown holds still trusted the flag alone, guarded only
  by the field description and one line of the instruction. In the 29 Dec look the model set the flag on both
  books of both replies of a conversation in which the reader named neither. The refusal message for a dismissed
  book also told the model it could retry with the flag when the reader had only described the book.
- **Solution**: with the flag on a book whose latest pitch row is `Dismissed` (`pitches.dismissal_holds`, the
  rule `block_reason` uses), `_present` runs the check the recent read has (`names_title` over `_reader_texts`;
  for a later volume also `names_volume`). Unnamed: refused as `dismissed` with a message saying the Not for me
  stands and to ask the reader; nothing written. The hold is read with the latest pitch row locked `FOR UPDATE`
  before the decision and held to `clear_dismissal`, so a Not for me given in between waits. The `dismissed`
  refusal text now says the flag works only when the reader wrote the title. The cooldown is unchanged.
- **Residuals** (the word check is the second lock, behind the model setting the flag on that very book, and it
  reads no meaning; it reads only the message the reader just sent): (a) a reader turning the book down by name
  names it ("Not X again", "Anything but X", "X, not for me", "Stop suggesting X"), and so does "something like
  X", but only in that very message (rare); (b) a title that is an ordinary word is named by ordinary prose ("Is it
  any good?" names "It", "something to read at home" names "Home"; "The Road", "Room", "Still Life"), likewise only
  in the latest message; (c) a book also held as a later volume has its Not for me lifted by its series and number
  (ADR-128), and `CHAT_SERIES_ORDER` is on in production; (d) the field description and the instruction still say
  "named or described", so a described ask costs one refused call (two at most, no loop), and the reader is asked
  to write the title: a "yes" to the Librarian's question, or a title written earlier, is refused again. A pick
  with the flag reads, and locks, its latest pitch row, one statement more.
- **2026-12-29, review of #393**: the first message suggested "You passed on X before; want it anyway?"; a "yes"
  to it could never lift the hold (the title was only in the Librarian's question), a dead end worse than main for
  that reader. The message now asks the reader to write the title and names the card's Undo where the APP NOTE
  shows it; a dismissed recent read's `already_read` message now says it is Not for me too.
- **2026-12-29, owner's decision**: "only the latest message". Only the message the reader just sent can lift a Not
  for me (`_dismissal_texts`, from `turn_context`); the recent-read and later-volume holds keep the conversation
  window. A title typed while dismissing the book in chat no longer names it for a later wrongly set flag.
- **Prevention**: a flag the model sets must never stand alone in front of a write that undoes the reader's own
  choice; check it against what the reader wrote, in code, at the write.

### 2026-12-29 - A stale chat Save offered an Undo that removed an earlier save (#309)
- **Issue**: a reply loaded in one tab, the same book saved in another, then Save tapped on the stale row:
  the row showed "Saved / Undo", and Undo removed the entry the other tab had made.
- **Root Cause**: POST /api/to-read returns the entry already on the list for a repeat save and threw away
  the service's `created` flag, so the row took every answer that was not "reading" as its own new save.
- **Solution**: the POST's entry carries `created`; the client types it (`SavedToReadEntry`) and the row
  offers Undo only when it is true, else shows "On your list". The To Read page's Add has no Undo of an add
  and was not affected.
- **Prevention**: an Undo must be decided by what the server says this request did, not inferred from the
  entry's state or source, which another tab can share.

### 2026-12-29 - Replies showed raw web links, some of them made up
- **Issue**: 41 of 565 recorded replies with books (made-up readers) hold a link such as
  "[Shorefall](https://app.thestorygraph.com/books/<our own book id>)". Six had our id in another site's address
  and lead nowhere. The chat has no links in replies, so a reader saw the raw text, brackets, address and all.
- **Root Cause**: the model writes links out of habit. No instruction asks for them and nothing checked them.
- **Solution**: `chat/reply_text.without_links` turns a markdown link into its words, before the reply is stored
  and shown, and for replies stored earlier when a chat is opened again. Links to shops and libraries are on the
  book's card.
- **Not changed**: an address on its own, without words, stays. The model still reads its earlier links in a chat
  that is going on.
- **Prevention**: read whole replies after a run, not only the checks: none of them looks at a reply's text.
- **2026-12-29, again (#347):** "[analysis still running](javascript:void(0))" reached three replies of the first look:
  the cleaner took only http(s) targets. Now any markdown link becomes its words whatever its target (javascript:,
  mailto:, #, a relative path, none), and an image `![alt](target)` its alt words, until nothing changes (at most four
  passes: a link around an image takes two). Residual: a tag with a parenthesis straight after it and no space inside,
  "[New](1815)", loses the parenthesis, because CommonMark reads it as a link. No instruction file writes "(...)" right
  after a tag.

### 2026-12-28 - Two eval tests ran the main checkout's code when started from a worktree
- **Issue**: two tests of `test_evals_runner.py` start a Python process of their own. Started from a worktree, that process
  imported `agentic_librarian` from the main checkout. A change in the worktree was not tested, and a fault put there on
  purpose went unnoticed.
- **Root Cause**: the virtual environment belongs to the main checkout and names its `src` as the place of the package.
  pytest puts the worktree's `src` first for itself; a child process does not inherit that.
- **Solution**: the tests pass `PYTHONPATH` with the `src` of the tree they stand in (`_own_source`).
- **Prevention**: a test that starts a process says which source tree it runs.

### 2026-12-28 - A year the Librarian sent as text was refused, and a book was logged as read today
- **Issue**: `update_reading_status(year="2025")` answered "year must be between 1900 and 2026; got
  '2025'". The review of PR #352 counted 19 calls with a year in the recorded eval runs of the made-up
  readers: all 19 sent text and were refused, and after one of them the book was logged as read today.
- **Root Cause**: the check took only an `int`. The declaration says integer, but ADK does not convert what
  the model sends. `api/to_read.py` already accepted a year in text; the chat tool did not.
- **Solution**: `_as_year` reads four digits with or without spaces round them, and a whole float. Anything
  else is refused and logs nothing, a blank included: taken for "not given" it would log a read of today.
- **Not changed**: `add_book_to_history` has no `year`. ADK drops an argument a tool does not have, so a
  year sent to it by mistake is lost without a word and the read is logged as today.
- **Prevention**: a tool checks what models send, not what its declaration asks for (`_as_limit`, `_as_year`).

### 2026-12-28 - No chat agent was told today's date
- **Issue**: in all 15 recorded eval runs of "What new science fiction has come out this month?", made
  in December 2026, the Librarian or the Explorer asked the web about 2025. The Librarian also had
  nothing to turn "I finished it last week" into a date with.
- **Root Cause**: the date was nowhere in what the models are sent: not in the instructions, not in the
  app note (which a new chat did not even have), not in the Librarian's request to the Explorer. The
  tools knew it (`date.today()`), the agents did not.
- **Solution**: code tells it, with no switch, in one line (`thread_note.date_line`): "Today's date:
  Monday, 28 December 2026 (2026-12-28)."
  - To the Librarian as the first line of the app note, which every message now has, a chat's first one
    included. When the books for it cannot be read the note says so: its instruction calls the note
    the list of what it pitched, so a note without a list would mean that it pitched nothing.
  - To the Explorer behind every request, in the block of `chat/brief.py`; with `CHAT_AGENT_BRIEF` off
    the date is all the block says. The command line's Librarian and both one-shot backends get it too.
  - Not in the instructions: they come first in every request, and the same bytes each time are what the
    provider can cache. They and their hashes are unchanged.
  - The turn plan reads the clock once per turn (`TurnPlan.today`), so a process that runs for days
    tells the right day and a turn that runs past midnight keeps to one.
- **Time zone, as first fixed** (the next change below made it the reader's own date in the web chat): the
  server's date, in production UTC. The app did not know the reader's zone, and the
  chat's two history tools refuse a date after the server's, so telling a later one would make "today" an
  error. (So do adding a book by hand and editing the history; the To Read page allows one day more.)
  - West of UTC it is tomorrow's date from the late afternoon on: from 16:00 in winter and 17:00 in summer
    in Los Angeles, from 19:00 and 20:00 in New York. On a month's last evening "this month" is the next.
  - East of UTC it is yesterday's date in the morning: until 11:00 in Sydney (10:00 in winter).
- **What is logged, before and after.** Before, the Librarian passed no date and the tool took the server's.
  After, it is expected to count back from the date it is told.

  | The reader's clock | Says "finished it" | True day | Before | After |
  |---|---|---|---|---|
  | New York, 28 Dec, 12:00 | today | 28 Dec | right | right |
  | | yesterday | 27 Dec | 1 day late | right |
  | | last week | 21 Dec | 7 days late | right |
  | New York, 28 Dec, 20:00 | today | 28 Dec | 1 day late | 1 day late |
  | | yesterday | 27 Dec | 2 days late | 1 day late |
  | | last week | 21 Dec | 8 days late | 1 day late |
  | Sydney, 29 Dec, 08:00 | today | 29 Dec | 1 day early | 1 day early |
  | | yesterday | 28 Dec | right, by chance | **1 day early** |
  | | last week | 22 Dec | 6 days late | 1 day early |

  - **One case gets worse**: "I finished it last night", said in the morning east of UTC. The server's date
    happened to be the reader's yesterday; counting back from it goes one day too far.
- **Then, the reader's own date**: the browser sends its time zone's name with each chat message, and the
  turn runs on the date there (`core/reader_date.py`), for both agents and as the history tools' default
  and upper limit. All nine rows of the table are then right. Without a zone, or with an unknown one, the
  server's date holds as above. The history edit page takes one day more than the server's date, as the
  To Read page did: it sends an entry's date back unchanged, and would have refused this morning's read.
- **Residual**: no paid run has shown yet that the searches now name the right year. The Analyst and the
  Critic are not told the date. The Claude command-line chat's Explorer gets it only if its Librarian
  passes it on. The eval cannot check the year: its records keep the Explorer's search queries only as a
  count, and a new expectation in the case file would change the case-set hash, so that recorded runs
  could no longer be compared with new ones.
- **Prevention**: `test_todays_date.py` reads what every agent is sent in a whole turn, on two days in
  one process. A fact the tools take from the clock is one the model does not have until it is told.
### 2026-12-28 - The Analyst could be told that a reader did not enjoy the kind they read most (GH #344)
- **Issue**: with the reader profile on, a reader who gives mostly threes and fours could have their main
  kind of book ruled out as a target. Found in a simulation; no reader's profile met the rule in
  production when it was checked (2026-12-28).
- **Root Cause**: "rated low" is half a star under the reader's own average, so whatever they read most has
  many books under it. The instruction asked the Analyst to infer a dislike from those counts alone.
- **Solution**: `ranking.is_disliked` also asks for an average rating half a star or more under their own, and
  the profile marks the entry (ADR-117). The first version compared an average over all of a kind's books with
  a usual of the last 50, so a reader who had become more generous still had their main kind marked; a review
  found it before the merge. The average is now also held against everything they rated.
- **Prevention**: a threshold measured against a reader's own average is tried on readers who like
  everything they read, and on ones whose ratings have moved, not only on ones with a kind they dislike. Two
  averages that are compared cover the same books. Arithmetic is done in code, not in a prompt.

### 2026-12-27 - The Critic judged books it could not open, and was not told (#182)
- **Issue**: `get_work_details` returned `{}` for anything but a work id. In 15 recorded eval runs
  (made-up readers) 212 of the Critic's 463 look-ups came back empty, 22 of 81 with production's
  configuration. In the 57 Critic runs with an empty look-up, a word search of its answers found none
  that mentions it.
- **Root Cause**: the Librarian often names books to the Critic by title only, and the Critic can pass
  on only what it was given. The guard of 2026-05-31 made that harmless for the run, and silent.
- **Solution**: the turn context keeps the books found in the running turn (`turn_context.found_books`):
  what the catalog searches returned, whichever agent searched, and the id `enrich_and_persist_work`
  resolved a title to. `get_work_details` opens a title, alone or followed by its author, when exactly
  one of them has it (`title_match.is_title_of`), and then also returns that book's `work_id` and
  `authors`. A title `enrich_and_persist_work` was asked for is noted before the look-up, without an
  id: when that fails, the turn still knows that a book of this title and author was meant, and the
  title alone no longer opens a namesake. In a turn a look-up that opens nothing answers with an error
  result; outside a turn it is `{}` as before. The declaration the model sees is unchanged. Replayed on
  the recorded look-ups: 172 of the 212 now name a book, 170 of them checked by title and author; 40
  still open nothing (ids cut short or made up, titles with a series number or a year behind them,
  books no search of the turn found).
- **Why not simply the one catalog work with that title**: it repairs no more (171), and it would open
  a namesake whenever the book meant is one from the web that the catalog lacks. Two pairs of different
  books share a title among 1,186 works ("Relentless", "Insatiable"). `match_strength` is too loose
  here as well: of the 15 catalog titles with a colon, several start with the name of a series or of
  another volume, so "Mistborn" would open "Mistborn: Secret History".
- **Residual**: a bare title still opens the found book when the Librarian means another book of that
  title which the turn has not noted: a web find it never tried to look up, or one it knows from
  `get_to_read_list`, `recall_pitches` or the app note. None of the 526 recorded web finds shares its
  title with another author's catalog book. Three of the 172 open a record that mixes two books of one
  title: "The Kingdom" (credited to Nesbø, Cussler and Blackwood) and, twice, "The Pioneers" (credited
  to McCullough and Cooper; asked for as McCullough's, its description is Cooper's). Their ids open the
  same records: the fault is the catalog's (#230), not the look-up's.
- **Prevention**: a tool whose input a model copies from another model's prose must expect the prose
  form, and a failed look-up says that it failed. An empty result is an answer.

### 2026-12-25 - Hardcover answered a title shared by several books with another author's, or with a comic adaptation (GH #230)
- **Issue**: asked with the right title and author, Hardcover's lookup returned a different
  book: Jack Campbell's "Relentless" for R. A. Salvatore's, James Clavell's "Whirlwind" for
  John Ferling's, the sequel "Killer Instinct" for Patterson and Roughan's "Instinct",
  K. A. Applegate's "The Beginning" for Kate DiCamillo's, and for Robert Jordan's novel "The
  Eye of the World" the first issue of its comic adaptation (Robert Jordan AND Chuck Dixon,
  comics genres). The guard refused the first four (no Hardcover data; weaker sources filled
  the book) and accepted the comic. The likeliest origin of the 17 works found carrying two
  books' authors and details (the #230 rebuild rehearsal).
- **Root Cause**: (1) `HardcoverScout._find_hit` searched by the title alone, 10 hits.
  Hardcover orders by how well the words match, then by readers, so for a shared title the
  page held the most-read books and lacked the asked one (live, 2026-12-25: "Relentless" 340
  matches, "Whirlwind" 193, "Instinct" 513, "The Beginning" 1,722; none of the asked books in
  the first 25). For "The Eye of the World" the novel matches but ranks below 25 or more comic
  issues whose titles, series names and alternative titles repeat the words; sorted by readers
  it is first. (2) With no acceptable hit, `_select` still took the best-ranked one, another
  author's, which the guard then refused. (3) The comic carries "The Eye of the World: Book One
  of The Wheel of Time" among its alternative titles, so it ranked and passed as a direct match.
  (4) Hardcover holds DiCamillo's book only as "Orris and Timble: The Beginning", a shape the
  title rule had no tier for. ("Instinct" is filed under its US title "Murder Games", with
  "Instinct" among its alternative titles: found once it is among the hits.)
- **Solution**: (1) unless the first page holds the book by its own title and the author, and
  when Hardcover found more matches than the page holds, a second search for the title and the
  author, most-read first, 25 hits; both pages are ranked together, so a match by the book's
  own title beats one by an alternative title. (2) No hit is picked when the best one is a
  record the guard always refuses. (3) The guard accepts "<series>: <title asked for>" as a
  subtitle match when the source lists that series on the record (Hardcover only). (4)
  `ScoutManager.corroborate` (end of `collect`): when another catalog record the guard accepts
  contradicts Hardcover's (comics genres on Hardcover's side only, a contributor only
  Hardcover lists, no shared ISBN), Hardcover is asked for the book holding the other
  record's ISBN (`lookup_by_isbn`: an exact match in the hit's own `isbns`, because the search
  answers an ISBN it lacks with its nearest match; each request sent once with the light
  timeout). A record found that way is kept (it holds that ISBN). Otherwise Hardcover's record
  is kept when it names the asked title by its own title and left out when it matched only by
  an alternative title or a subtitle. The edition fill makes no extra request
  (`bounce=False`). (5) Review of PR #331: an empty duplicate by the author (no reader, no
  ISBN) ranks below the author's real record; a failed second search keeps page 1's pick
  (marked `lookup_incomplete`, which a `must_answer` caller is told of); the series-in-front
  tier needs a listed series even in the guard, so the ISBN cross-check refutes "Saga 2:
  Origins" for "Origins" as before; genres are matched whole ("comic-fantasy" is not comics);
  kept checkpoint answers are stamped with `HARDCOVER_LOOKUP_VERSION` (2) and older ones are
  asked again. Live after the review fixes (15 requests, three a book): all five found as the
  asked author's book; Whirlwind is still Ferling's 0-reader record 933297 "Whirlwind" (no
  English ISBN), not his fuller 880331 "Whirlwind: The American Revolution and the War That
  Won It": 933297's index entry holds ISBNs, so the empty-duplicate rule, which must keep a
  new release with ISBNs selectable, does not demote it. The novel's ISBN 9780812511819 leads
  to the novel's own record (book 77104) in two requests.
- **Prevention**: a search page is a sample, not the catalog: when the asked author is not on
  it, ask again with the author rather than settle for what is there. A selector should never
  return what the gate after it is certain to refuse. Record the live answers that went wrong
  as fixtures (`test/data/hardcover_same_title.json`). An answer kept between runs must say
  which version of the lookup gave it, or a fix never reaches the works already asked about.
  Residuals: selection judges the search index's `author_names`, the guard the book's
  `contributions` (the same people live; a record whose index lacks a credit is declined);
  a 0-reader record with no ISBN is the pick only when the author has nothing better, but a
  0-reader duplicate whose index holds ISBNs (Whirlwind 933297) still beats the author's
  fuller record of the same book; an author spelled differently from Hardcover can
  make the second search find nothing; more than 25 of the author's books matching the title
  words can push an obscure one off the sorted page; a Hardcover record with no other source
  to compare, or compared only with Open Library (no genres), is not checked; the series
  backfill and the work rebuild ask each source on their own and do not run the
  corroboration step.

### 2026-12-25 - A failed Google Books request printed its URL, and so its API key, into the service log (found in GH #322)
- **Issue**: `APIScout._make_request` printed `Warning: <scout> request failed: <the error>`.
  `requests` and urllib3 put the request URL in an error's text ("... for url: <URL>", "Max
  retries exceeded with url: <path and query>"), and the Google Books search carries its API
  key and the title asked for in the query. So a Google Books request that failed (a 403, or
  a 429 that outlasted the retries) wrote the key into Cloud Logging. Seen locally with a fake
  key against a local server. The prod log holds no such line in the 30 days to 2026-12-25
  (0 `GoogleBooksScout request failed` lines), so no key is known to have been written.
- **Root Cause**: the line was built from the exception's own text.
- **Solution**: the line is built from two parts only, the HTTP status the request ended on
  and the error's class: `Warning: GoogleBooksScout request failed: HTTP 429 (RetryError)`.
  Hardcover's lines keep the words and the `401` / `429` the runbooks search for.
- **Prevention**: `test_scout_request_text.py` drives the real Google Books search against a
  local server with a fake key, for a 403 and for a 429, and checks stdout, stderr and the
  WARNING-level log. Never print an HTTP library's error text: it holds the URL.
- **Not fixed**: urllib3 itself logs `Retrying (...) after connection broken by ...: <path
  and query>` at WARNING when a retried request times out or its connection breaks, and with
  no logging configured that reaches stderr. Seen in a local test's captured log; the prod
  log holds no such line in the same 30 days.

### 2026-12-25 - The edition sweep ran its 35 fills at once, Hardcover rate-limited them, and the fills read that as "Hardcover has nothing" (GH #304)
- **Issue**: the full apply of the edition sweep queued 35 fills in one go. Nine Hardcover
  requests failed between 02:09:12Z and 02:09:41Z with "too many 429 error responses", and
  about ten fills were completed from Google Books, Open Library and the model alone and
  answered `done`. An edition with any detail is never planned by the sweep again. Queued
  again by hand, one every ten seconds, eight of the ten changed: dates filled, page counts
  corrected, two ISBNs replaced by Hardcover's.
- **Root Cause**: two faults. (1) `edition_fill_sweep._apply` called the enqueue in a plain
  loop. The queue runs four tasks at a time, a fill takes a few seconds and asks Hardcover
  two or three times, and Hardcover allows 60 requests a minute on a key the app shares. The
  five-edition canary was too small to show it. (2) A 429 that outlasts the HTTP session's
  retries (`_API_RETRY`: four tries inside six seconds, Retry-After not honoured) makes
  `APIScout._make_request` print a warning and return `{}`; `HardcoverScout._graphql` raises
  `SourceUnavailableError` for that; `ScoutManager.collect` catches every scout's exception,
  prints it and leaves the scout out, exactly as it leaves out a source with no record. The
  pass (`two_phase.complete_edition`) could not tell the two apart. A timeout, a 5xx and a
  refused key take the same path: it is how the fills of 2026-12-20 to 23 fell back to the
  other sources while Hardcover's key was expired.
- **Solution**: (1) the apply gives each fill a start time (`schedule_time`, which the
  enqueue already had for the over-budget deferral), one every `--interval-seconds`, 30 by
  default and never under 10; the first is the app's own task with no schedule. Cloud Tasks
  holds each task till its time, so the apply still ends in seconds. The times are counted
  from the later of the operator machine's clock and the database's: a container clock that
  lags would put the first start times in the past, and Cloud Tasks would run those fills
  together. At 30 s the sweep sends about 4
  Hardcover requests a minute and 36 at the worst (three Author credits x one search and
  five book requests), of 60. The apply prints the schedule with the time of the last fill,
  the dry run prints how long its plan takes; the report and its pin are unchanged. (2)
  `ScoutManager.collect` takes `must_answer`, a list of source names: when one of them did
  not answer it raises `RequiredSourceUnavailableError` and asks no scout after it. The
  completion pass names Hardcover. It then stores nothing and answers `source_unavailable`;
  Google Books, Open Library and an audiobook's model call are not made on that delivery.
  The endpoint answers 503, the queue delivers the task again (10, 20, 40, 80, 160 s
  apart at the soonest; Cloud Tasks documents a harder backoff after a 503, not measured),
  and the sixth run answers 200 `gave_up` with `reason: hardcover_unavailable` in
  the completion line. The edition stays empty and the sweep plans it again. Every "did not
  answer" counts, not the 429 alone: the pass cannot tell a short outage from a long one,
  waiting costs six short runs, and not waiting is a permanent second-best fill. The fast
  pass, the deep pass and the ETL do not name a source and behave as before. An import's own
  lookup is the fast pass and is unchanged too, but an import row that gives an existing
  work a format it has no edition for queues this same fill (`two_phase.add_read_event`),
  so those fills now wait and give up like any other. An import is the app's largest
  Hardcover burst, so they are the fills most likely to meet a 429: five of them giving up
  inside ten minutes pass the `tasks-attempt-failures` floor and page (found by review of
  PR #321, read from the code; not seen in prod).
- **Prevention**: a batch tool that queues work for a rate-limited upstream states that
  upstream's limit and its own worst-case requests a minute, in the code, and paces to
  them; a canary of five cannot show a rate limit. A caller that catches a source's errors
  must keep "did not answer" apart from "has nothing" wherever the answer is stored for
  good. Still open: the fast pass (a reader adding a book) and imports read a Hardcover
  outage as "no record" too, and store what the other sources give; the deep pass does not
  ask Hardcover.

### 2026-12-24 - Two edition fills of the #304 canary missed details the sources hold (GH #304)
- **Issue**: the five-edition canary of the edition sweep left two editions with second-best
  details. The ebook of "A Bargain So Bloody" got 497 pages and no ISBN; Hardcover holds its
  ISBN (9781966921097) and date. The audiobook of "Cinder" got a length and a narrator and
  no ISBN or date; all three catalog sources hold them. An edition with any detail is never
  planned by the sweep again, so both were permanent.
- **Root Cause**: (1) `HardcoverScout._fetch_book` asked only for editions labelled English.
  Hardcover leaves the language empty on many editions; that book's ebook and audio editions
  have none, so the picker was handed the paperback alone. With no edition of the medium
  selected, the record's page count fell back to the book's own, which is the paperback's
  (`selected.get("pages") or book.get("pages")`). (2) `two_phase.complete_edition` asked the
  scouts under `next(...)` of the work's Author credits, in whatever order the database
  returned them. The work is also credited to "Perfection Learning Corporation" (a
  publisher). Under that name Hardcover still finds the book (it searches by title) and the
  record guard refuses the record whole, as another author's
  (`record_guard.judge_record`: "author: the title matches but none of the record's
  contributors is the author"; discarded in `ScoutManager.merge`). Only the audiobook
  model's answer was left. The second-source ISBN check was not involved: it keeps an ISBN
  no other source can speak to.
- **Solution**: (1) the book query also asks, as a list of its own, for the 20 most-used
  editions with no language (`language_id: {_is_null: true}`, checked against the live API
  on 2026-12-24). They are a fallback: looked at only when no English-labelled edition fits
  the medium, so every book that had one keeps its pick. One is a candidate only when its
  title is the book's (a direct match, no "(German Edition)" bracket), its ISBN, if any, is
  in an English-language group, its country, if any, is English-speaking, and a print
  edition says print in its format text. The live check showed why the ISBN group alone is
  not enough: Harry Potter's unlabelled editions include Russian, German and French ones
  under 978-0 and 978-1, and a Russian ebook filed as "Read". The record says when such an
  edition was selected, and the narrator repair never treats that as a verified fill. The
  completion pass passes `edition_only=True`: Hardcover then gives no book-level page count
  and Google Books gives its volume's count only for that volume's medium. A new work's
  first edition keeps the book-level count (ADR-075). (2) a work with ONE Author credit is
  filled as before. For a work with several, the catalog sources alone are asked under each
  credit in name order, at most three; the asking stops at the first credit two of them
  stand behind (a record that lists that name), otherwise the credit more of them stand
  behind is chosen, then the one a higher-priority source stands behind. The model scout is
  asked once, under the chosen credit, and the chosen credit's catalog answers are kept, not
  asked for again (`two_phase._choose_author_credit`; `ScoutManager.collect`, `supporting`,
  `merge`). A further credit is asked about only while the rounds so far took 60 s or less,
  and never past the third. With a credit left unasked, the fill goes on under the best
  credit a catalog source stands behind and stores nothing only when none does. (3)
  `/internal/complete-edition` gives a task up after five redeliveries. The bound was two
  at first; the live queue retries 0.1 s, 0.2 s and 0.4 s apart, so two were spent inside
  one second of a database restart. `infra/08-cloud-tasks.sh` now sets `--min-backoff=10s`;
  the change to the live queue is the owner's to make.
- **Prevention**: a filter on a field a source often leaves empty hides rows; ask what the
  source does when the field is not set before filtering on it. A value that describes
  another row (the book's page count on an ebook edition) is worse than no value when
  "has any value" is what a later tool reads as done. A pass that reads "the first" of an
  unordered relationship has no defined input: pick by a stated order, and by evidence when
  a wrong member can exist. And a fix for one caller that changes a shared picker changes
  it for every caller: the first version of this fix let an unlabelled edition compete
  with labelled ones and ran the model once per credit; review narrowed both (PR #318).
  A bound on redeliveries has to be set against the queue's real backoff, read from the
  queue, not against a number in a script. Residuals: the deep pass (`_enrich_deep_pass`)
  still takes the first Author credit for its model prompts; a translation with no
  language, country or non-English ISBN passes the unlabelled-edition rule when its title is
  the book's, alone or with a bracket holding its own series name or subtitle, and the book
  has no English-labelled edition in the medium; a wrong credit two catalog sources stand
  behind is chosen; until the queue's minimum backoff is raised, six failed deliveries can
  pass in about three seconds and the fill is given up; a fill that finds no ISBN, page
  count or length leaves the edition `empty`, and it is planned again when an operator next
  runs the sweep.

### 2026-12-24 - The works-merge apply printed more recomputed author profiles than the report held (GH #285)
- **Issue**: the prod apply of 21 `works_lookup_rule` clusters printed
  `recompute_author_profile 23`; the reviewed report held 16 `recompute_author_profile:<id>`
  tokens. Nothing was skipped and every other count matched, so it read as the apply doing
  work nobody reviewed.
- **Root Cause**: two units of counting. The tokens are a set over all clusters
  (`works_merge_tokens`): an author once. The apply recomputed and counted per cluster
  (`apply_works_merge`): an author with books in several clusters once for each. The report's
  own per-cluster lists (`recompute_author_profiles=[...]`) hold 23 entries, 16 distinct. No
  author was recomputed that the report did not name; the repeats were wasted work only.
- **Solution**: the apply gathers the authors of the clusters it merged and recomputes each
  once, after the last cluster; the printed count is the number of tokens. Runbook step 3 says
  what to expect.
- **Prevention**: a count an operator compares with the reviewed report must count what the
  report's tokens count. The CLI round-trip test seeds one author in two clusters and asserts
  the printed number equals the number of tokens.

### 2026-12-24 - A deep-pass redirect row could make a kind-label pair mergeable with no review (GH #285)
- **Issue**: a `detected_duplicates` row with `source=deep_pass_redirect` between "X" and
  "X: A Novel" made the pair an applyable `works_detected_duplicates` cluster, though the tool
  refuses to merge that pair on the lookup's word (the label can name another book) and no
  person had judged it. Found by review of PR #306.
- **Root Cause**: the feed class took every row as evidence, whatever its source. A redirect
  row is written when persist's exact title-and-author match lands on another row
  (`two_phase.enrich_deep`, `persist_enriched_work`): the two titles were the same string
  then. Nothing in the code gives a title a kind label, so the shape needs a title edited by
  hand after the row was written; the row is then stale.
- **Solution**: `_why_not_applyable` blocks a cluster in which a feed row no operator promoted
  directly joins two works whose titles match only by a part of the rule the tool does not
  merge on (`works_conflict_blocked`, with a `CONFLICT:` line naming the label).
  `--promote-pair` on that pair merges it, as it resolves a conflict.
- **Prevention**: evidence written by a machine for one situation is not evidence for
  another; when a rule gains a part (PR #306's kind label), check every class that can join
  the same pair, not only the class the rule feeds. Residuals: a redirect row between two
  works whose titles the rule does not pair at all is still applied; and the block is for a
  row DIRECTLY between the two works, so a kind-label pair joined through a third work ("X"
  with "X (S, #1)" by the rule, a redirect row from there to "X: A Novel") is still one
  applyable cluster, as it was before. The plan shows it (the `why:` lines and the label
  NOTE); a unit test pins it as a known residual.

### 2026-12-23 - Three editions carried impossible publication dates (GH #241)
- **Issue**: Dungeon Crawler Carl's earliest edition in prod was dated 2034 (found while
  choosing books for the #193 trial). A read-only count found exactly three impossible
  edition dates among 829 dated editions: 2034-10-10 (Dungeon Crawler Carl, ebook),
  0006-01-01 (Silver Elite, hardcover) and 0180-01-01 (Meditations, ebook).
- **Root Cause**: the dates came from the metadata source as they were, and nothing checked
  them. Hardcover's own edition records hold `release_date` 0006-01-01 and 0180-01-01 for
  those two ISBNs (read from its API on 2026-12-23, once the key worked again). The third
  edition carried the ISBN of another book: 9781638492993 is the graphic novel "Dungeon
  Crawler Carl (Graphic Novel): Crocodile", and the 2034 date and page count came with it.
  The first explanation written on the issue (a date parser reading Open Library text, and a
  copy from the work's year) was a guess made before the code was traced; the code trace
  disproved it and the issue comments were corrected.
- **Solution**: `core/publication_dates.py` (PR #296). An edition's date is stored only when it
  is a real date, not before 1450 (`EARLIEST_EDITION_YEAR`) and not more than 366 days ahead
  (`MAX_DAYS_AHEAD`); a work's first-publication year has the same upper limit and no lower
  one. It is checked where scout results are merged and again where the row is written; a
  refused value is stored as no value and logged with its source and title. The three rows
  were corrected with guarded one-row updates (each named the bad value it expected), with
  the owner's go-ahead: 2025-05-06, 2019-12-16, and for the third the ISBN cleared and the
  date and page count set to the ebook's (2020-10-02, 446).
- **Prevention**: a date from outside is data, not fact; the guard covers every writer of
  those columns. State a root cause on an issue only after reading the code or the source's
  record, and say "not traced" until then. A wrong ISBN brings every field of another book
  with it: when one field of an edition is impossible, check whose ISBN it is before fixing
  the field.

### 2026-12-20 - The Hardcover key expired and nothing said so
- **Issue**: books added between 2026-12-20 and 2026-12-23 got their details from the
  lower-priority sources only. One work was stored with next year as its year and a single
  genre; one edition got an ISBN and page count that Hardcover later replaced. Prod logged
  three 401 answers from Hardcover (two on 12-20, one on 12-22) and no alert fired.
- **Root Cause**: Hardcover's API tokens expire (this one on 2026-12-20). The metadata scout
  treats a failed source as an empty one and goes on to the next, which is right for an
  outage and silent for an expired key. No alert policy watches a source answering 401.
- **Solution**: the owner replaced the key locally and added a new version of the prod secret
  `librarian-hardcover-key` (2026-12-23); no 401 since. The three works added in the gap had
  an edition fill queued again (two changed, one found nothing new). A work's year and genres have no
  refresh path, so those stay as stored until fixed by hand (GH #187 holds both gaps).
- **Prevention**: the key's expiry date is in the token; note the next one when replacing it.
  GH #187: an authentication or out-of-credits answer from a source is an outage to report,
  not an empty result to fall through.

### 2026-12-23 - A format chosen at Start reading, or a read logged in a new format, never got its edition's details (GH #304)
- **Issue**: a reader started a book as an audiobook; the catalog kept only the edition the
  work was added with (an ebook, the default) and never fetched the audiobook's ISBN, length
  or narrators, so it got no narration style either. In prod (2026-12-23): one Reading now
  entry whose format had no edition, and 36 editions with reading history and no details.
- **Root Cause**: three steps that each looked finished. Start reading wrote the format to
  the To Read entry only (`toread.start`, called by `POST /api/to-read/{id}/start` and by
  `update_reading_status`). `two_phase.add_read_event` created the edition for a new format,
  empty, when the read was logged. And the pass that fills an edition
  (`two_phase.complete_edition`) was queued from one place only, the history format edit
  (`PATCH /api/history/{id}`). The pass existed and worked; nothing asked for it.
- **Solution**: `enrichment/edition_fill.py`. Start reading (both doors) makes sure the work
  has an edition in the chosen format, in the transaction that moves the entry. A logged
  read that creates an edition, and a Start that does, queue the completion pass for it:
  only the creator, after its transaction has committed, with no session open, best-effort
  (a queue failure never fails the reader's action). The queueing for a logged read lives
  in `add_read_event` itself, so every path that logs a read has it. The pass also dates an
  edition that has no date (`merge_edition_and_narrators(fill_missing_publication_date=True)`,
  passed only by `complete_edition`): it only ever meets an existing edition, and the merge
  never dated one, so the date it fetched had always been dropped. The completion enqueue
  has a 5 s deadline and one more try on UNAVAILABLE. Existing empty editions are a separate
  operator pass (dry run and a reviewed list first).
- **Prevention**: when a path creates a row that another process is meant to fill, the same
  change must say who asks for the fill, and a test must assert the request (its arguments,
  that it follows the commit, that no session is open), not only the row. "Created empty,
  completed later" with one caller of "later" is the pattern to look for. A new way to
  reach a queue also needs every guard that stands in front of the old ways: the eval
  harness replaced only the deep-pass enqueue, and an eval case starting an audiobook, run
  where the Cloud Tasks variables are set, would have queued on the real queue
  (`evals.suite.recording_enrichment` now replaces
  `edition_fill`'s seam too; found in the PR #307 review, not in prod). Residuals: the
  queueing is best-effort and nothing queues a lost fill again; a pass that ends "empty",
  which includes every scout failing at once, is final; no sweep covers editions
  (`enrichment/edition_fill.py` lists every way a fill is lost).

### 2026-12-23 - The To Read rollout check could not see an imported pick resolved in the deploy window (GH #207)
- **Issue**: `docs/runbooks/to-read-rollout.md` §5 lists the picks the previous release resolved between the migration and the deploy, so that a book a reader dismissed, removed or finished in that window is not left on their list unnoticed. For an imported pick it could list nothing: both lists came back empty while the row stayed saved, or under Reading now. Found by review, not from a row seen in prod; the corrected check had not been run on prod when this was written.
- **Root Cause**: Migration `e5f6a7b8c9d0` copies an imported pick with `suggestion_id = NULL` (the spec's rule, ADR-070), and the "resolved" query joined `suggestions` on `to_read.suggestion_id`. The other query reads only picks that are still 'Suggested'. The PR ran the runbook's SQL by hand on a scratch database; no test executed it, so nothing asked what it returns for each kind of row the copy makes.
- **Solution**: A third read-only query in §5 finds the pick a row was copied from by reader, work, import shelf and the pick's `suggested_at` (which the copy stored as `created_at`). It keeps the untouched-row guard (`updated_at = created_at`), and a row with more than one possible pick is listed as `review` instead of one being chosen. No code or schema change; a repair of a found row is a separate, approved step.
- **Prevention**: SQL in a runbook is code. `test_to_read_rollout_check_db.py` reads the queries out of the runbook and runs them after the real sequence (pre-migration schema, the migration, the old release's writes, the new release's writes), on the schema the migration leaves and on head. When a migration treats one class of rows differently (here: no link for imports), every check written for it needs a case of that class.

### 2026-12-23 - A book already in the catalog got a second work when asked for in another spelling (GH #285)
- **Issue**: the Librarian's `enrich_and_persist_work` returned a new work id for a book the
  catalog held: "James S.A. Corey" against the stored "James S. A. Corey" in the eval runs, and
  in prod 22 pairs such as "Fourth Wing" beside "Fourth Wing (The Empyrean, #1)". Reader rules
  are keyed by work id, so already read, Not for me and the cooldown did not apply to the copy.
- **Root Cause**: `two_phase.enrich_fast` looked the book up by `_normalize` (case and
  whitespace only) on both title and author name. A Goodreads import stores the title cell as
  written, series label included (`imports/parsing.parse_rows` → `Work(title=row["Title"])`);
  chat asks with the bare title. The #95 creation lock was keyed on the same raw spelling.
- **Solution**: `two_phase.find_existing_work`: titles compared by `title_match.fold_title`,
  one side allowed to drop a trailing "(Series, #N)" label (`without_series_label`); author
  names compared without case, spacing, punctuation or decomposable accents
  (`narrators.name_words`). Two column-explicit queries (every author's id and name, then the
  matching authors' works); both folds run in Python. The creation lock is taken on the same
  folded keys. `update_reading_status` and the eval seeding (`evals/readers.resolve_book`)
  resolve through it too: with two rules, a book stored in the Goodreads form was "not found"
  by its bare title while `enrich_and_persist_work` returned that same work. Stored titles
  are not changed.
- **Prevention**: a subtitle stays part of the title ("Mistborn" / "Mistborn: Secret
  History"). The existing duplicates (works-merge tool) and the other reader rules in
  `pitches/service.py` (cooldown, "already read") are not covered: see the residuals above
  `find_existing_work`.
- **Follow-ups (same day, same issue)**: one of ten exact kind-of-book labels (": A Novel",
  ": Stories", ...; the lookup's own list, `two_phase._KIND_LABELS`) is dropped against the bare
  title; persist credits a new book to the ONE existing author row that is the same spelling
  in another spacing or punctuation (ADR-082 amended); `check_reading_history` compared title
  and author exactly, so a read imported as "Title (Series, #1)" was "Unread" for "Title": it
  now reads the reader's history across every work the lookup matches and names the stored
  title; and a pitch's reason (`suggestions.because_title`) is matched to the reader's
  history and list by the lookup's title rule (`pitches.history_titles`), so "because you
  loved Fourth Wing" still shows when the read is stored as "Fourth Wing (The Empyrean, #1)".
  The works-merge tool lists a kind-label pair ("X" / "X: A Novel") with its match kind and
  never merges it on the lookup's word (`works_lookup_rule_other_label`), and its dry run
  counts only the pitch reasons the surviving title will not match.
- **Built and removed in review (PR #306), never merged**: finding a book the catalog holds
  under its OTHER title (UK and US) through the sources' alternative-title lists. Three review
  rounds each found a new way for it to attach a request to another book: a record's bare
  `title` field offered as another title ("Mistborn: Secret History", split by the source
  into title and subtitle, attached to the stored "Mistborn"); a series, a boxed set or
  another volume listed as an alias; an asked title that numbers itself in a bracket
  ("Cinder (Book 2)") attached to volume one. No book is known to be stored under two titles
  in prod, so the feature was taken out; identity by the source's own book id is GH #300.
  Also caught there: the kind labels first reused the scouts' label pattern, which equated
  "X" with "X: A Prequel Novella" and "X: Special Edition"; author rows were first shared by
  the lookup's accent-dropping fold; and a name written all in capitals passed for initials
  ("JO WALTON" credited to "J. O. Walton").
- **Lesson**: a rule that ATTACHES with no review needs its own, narrower list. A rule written
  to REFUSE a wrong record (the scouts' guard) is not safe to reuse for accepting one, and a
  list a source fills in freely (alternative titles) is not evidence of identity.

### 2026-12-23 - A re-pitch in a turn that failed took the book's card away from the earlier reply (GH #293)
- **Issue**: A reply showed a card for a book. In a later turn the reader asked about that book again, the Librarian presented it (accepted), and the turn ended before its reply was stored (model error, client disconnect, process restart). On reload the earlier reply had lost the card and no reply carried it, so Save / Not for me for that book were out of reach. The To Read list was not touched. Named as a residual in ADR-071; traced from source for #293 and then reproduced by the new db test, which failed on main's code in CI before the fix.
- **Root Cause**: One row per reader and book, and `record_pitch` moved an existing row to the new turn (`turn_id`, `turn_position`, `conversation_id`) inside the tool's own transaction. The reply is stored later, in another transaction (`chat/turn.py`). Between the two commits the row pointed at a turn that had no stored reply, and a failure there made that permanent.
- **Solution**: The tool no longer moves a row that exists. It notes the move in the turn's context (`turn_context.pending_moves`) and `transcript.append_message` makes it (`pitches.move_to_reply`) in the transaction that stores the reply. A turn that stores no reply moves nothing. No migration; a successful re-pitch still moves the card as before. The rules that ask "pitched in this turn?" (the cooldown exemption, keeping reasons on a bare retry, the next position) also go by that note. The move waits at most 2 s for a lock and runs in a savepoint, so it can cost a card's move but never a reply.
- **Prevention**: Two commits that only make sense together are a window; put the second write in the same transaction as the fact it depends on (here: the reply existing). The regression test drives the real endpoint and tool against Postgres and asserts the reload, the list entries, the cooldown, the next turn's note, and every column of the re-pitched row and of the other card's row by naming the columns that changed (for the failed turn's new book: its turn, place, status, words and verdict). A unit test runs the real ADK runner to pin that the dict a tool writes (off the event loop) is the one the reply's write reads; no single test runs real ADK, the real tool and Postgres together, so that the halves compose is by inspection.
- **Not fixed (see ADR-071, amended)**: cards lost before this fix are not repaired, and cannot be told apart from #186 orphans. A failed turn's accepted re-pitch still restarts the cooldown, replaces the pitch's words, clears a dismissal when the reader asked for the book (the earlier card then shows it as undecided), and can give the earlier card a re-read mark; all of that predates the fix and shows now only because the card stays. The note of owed moves lives in the turn's own context: a chat backend whose tools run in another process or a fresh context must carry it back (`chat/backend.py` rule 4; the tool warns when it finds none).

### 2026-12-23 - The author style radar could draw a spoke that rested on one book (GH #267)
- **Issue**: The author overlay on the Analysis radar (GH #71) needs three of the reader's books by the author to carry a scale tag. A tagged book can lack a tag on some scale, so an author could have three tagged books and only one with a Warmth tag: the overlay then drew that one book's tag as the author's Warmth, beside spokes that rested on three books. Changing that book's tag moved the spoke from rim to centre. Found by reading the aggregation, not from a reader's report.
- **Root Cause**: `author_radars` counted distinct books with ANY scale tag, then only checked that each drawn axis had a score at all. Evidence was never counted per axis.
- **Solution**: Support is counted per drawn spoke, in distinct books (a reread adds a vote to the mean but no support): `axis_work_counts` per author, and `MIN_AXIS_WORKS` (the same three as `MIN_TAGGED_WORKS`) on every spoke the reader's chart draws. Below it the author's shape is withheld whole (`scores: null`), never drawn at zero or with a thin spoke. The note under the chart names the thin spokes ("Humor has only 2 and Warmth has only 1."). Means on supported shapes are unchanged.
- **Prevention**: A minimum-sample guard has to be applied to the quantity that is drawn (each spoke), not to a total that merely implies it most of the time. Tests cover the 3/3/1 case, rereads of the one tagged book, the 0-5 boundary, and a control whose means stay read-weighted. Residual: a reader whose own shape draws a spoke that few of their books carry at all (for example a scale added to the vocabulary later) loses every author overlay until three books per author carry it; the note says which spoke.

### 2026-12-17 - A book read long ago was offered without a re-read mark, and "reader asked" was set too freely (GH #282)
- **Issue**: A book finished more than two years ago could be offered with nothing on its row to show it was a re-read, so it read as a new pick. In the 2026-12-16 eval baseline this was most of the "already-read book offered as new" failures. Separately, after #251 the Librarian still set `reader_asked` when the reader had only named a series ("what's the next ... book?"), which lifted the refusal and presented volumes already read.
- **Root Cause**: The mark lived only in the wording of the reply ("[Re-read: last read YYYY]"), which the model often dropped; nothing in the tool or the row stated it. `reader_asked` was a flag the model set on its own judgment, with nothing checking that the reader had named the book.
- **Solution**: The app states the re-read from the reader's history: each chat row carries `finished_on` (latest finish on or before the day it was pitched), the row shows "Re-read - finished YYYY", and `present_recommendations` returns `re_read` and `finished_on`. `reader_asked` lifts `already_read` only when the reader wrote the book's title in this conversation (whole-word, article-aware match; a longer title by the same author does not count). Librarian prompt version 4 (ADR-096); ADR-100.
- **Prevention**: The eval scorer reads the app's mark (`reread_marked`) instead of counting a tag in the reply. A rule the model must remember to write should be a fact the app states from data. Named limits in ADR-100: a series named by its first book's title with no series word is not caught, and a reply that calls a marked re-read "new" still passes the scorer.

### 2026-12-16 - A chat turn failed outright when the Analyst answered in prose instead of its JSON (GH #279)
- **Issue**: In the eval baseline, 4 of 168 turns ended as "failed during turn": the reader would get an error instead of a reply. The Analyst's answer began "To provide a recommendation...", a reply in words instead of its `Targets` JSON.
- **Root Cause**: ADK checks `output_schema` after the model answers (on the Gemini API, an agent with tools and a schema only gets a `set_model_response` tool it may ignore). `LlmAgent.__maybe_save_output_to_state` -> `validate_schema` raised pydantic's `ValidationError`, which left the AgentTool's nested run and the Librarian's tool call and ended the turn.
- **Solution**: The Librarian's `on_tool_error_callback` turns exactly that failure (a `ValidationError` from ADK's `validate_schema` frame for the specialist's own schema) into `{"error": "The Analyst returned no result: ... Carry on without it."}` and logs one warning without the reader's text or the prose. Everything else re-raises unchanged (ADR-099).
- **Prevention**: The test drives the real runner and mesh with a scripted prose answer and asserts the reply, what the Librarian's next call received, the exact usage rows and the log line, plus that tool errors, a tool's own pydantic error and the call ceiling still propagate as before. Not covered: the one-shot pipeline (SequentialAgent steps, no AgentTool), where a prose Analyst or Critic still ends the run.

### 2026-12-16 - Word clouds on phones dropped words, sometimes the top one, and squeezed every word below a runaway leader (#265)
- **Issue**: At 360-412 px, with the 10 tropes and 20 style tags the API sends, the Analysis clouds left out words: in the QC harness 1-5 of 10 tropes and up to 9 of 20 style tags, often the top-ranked one. Separately, the size rule (smallest count to largest, power 1.4) put ranks 2-10 at 14-16 px whenever one trope had far more books than the rest.
- **Root Cause**: d3-cloud places words largest first and silently drops one it cannot place. `fitPx` let any word stretch to 85% of the cloud's width (or height, if vertical). Only the first word meets an empty cloud; a later word at 85% needs a whole free row or column, and the drops were exactly those words (long labels, vertical words, which a 0.6-tall phone cloud held small and so placed late). The drops were deterministic (the same words on every load), not bad luck. A flat list at the full cap also covered more of a phone cloud (0.83) than d3-cloud can fill.
- **Solution**: Size proportional to count (owner's rule). Below 600 px the cloud is laid out square with every word flat, and the drawn svg is trimmed to its words' measured height, so the extra room does not show as empty bands. On every width labels over 12 characters lie flat; the cap is lowered (the floor stays, sizes stay proportional) when the words would cover more than 0.6 of the cloud, counting a label longer than half the cloud as using its whole row; on a desktop later words fit to 60%. No word outgrows the top word, so it is placed first. Bold words (34 px and up) are now measured bold; measured at normal weight, the top style tag ran past the desktop cloud's edge. `planCloud` (pure) holds the rules; `qc-cloud-check.mjs` checks the real layout in the harness (dropped or clipped words), and a browserless packing model (`src/test/cloudPacker.ts`) checks it in unit tests.
- **Prevention**: A cloud that can drop words needs a check that counts what was drawn against what was given; screenshots cannot show an absence. When a fit rule says a word "fits", ask whether it still fits after the words placed before it (largest first). The real layout's outcome is random per browser session but sticky within one, so run the check in several separate launches before trusting a pass. A long top-ranked label still caps the whole cloud small on a phone (37 characters fit only at about 14 px), which is the cost of keeping the top word the largest.

### 2026-12-16 - The Librarian's own earlier replies reached the model as another agent's transcript (GH #271)
- **Issue**: From the second message of a web chat on, the model did not get its earlier replies as its own turns. Each one arrived inside a user-role message framed "For context: below is a transcript of what another agent did ... [librarian] said: ...". Confirmed in an eval rehearsal trace (a three-turn case: turn 1 normal, turns 2 and 3 quoted blocks). Plausible effects on follow-through across turns; not measured.
- **Root Cause**: Stored history is seeded into a fresh ADK session each turn (`runtime.astart_conversation`) and the replies were seeded with the author `"librarian"`, while the agent is named `"Librarian"`. ADK compares an event's author with the running agent's name exactly and treats any other author as a different agent. ADK also logged "Event from an unknown agent: librarian" on every such turn; nobody read that warning.
- **Solution**: The seeded replies carry `runner.agent.name`, read from the runner, so the two names cannot drift.
- **Prevention**: The old unit test asserted the wrong author (`["user", "librarian"]`), so it certified the bug. The new test drives the real runner and mesh with a recording model and asserts on what the model call receives (roles and text of every message). When seeding a framework's state by hand, test what the framework then sends, not the values you seeded.

### 2026-12-15 - The chat message box was hidden behind the phone's bottom tab bar (GH #263)
- **Issue**: On a phone, mid-thread, the text box and Send were not on screen: the message bar is pinned to the viewport bottom, but the fixed tab bar covers that strip, so the bar showed only when the thread was scrolled to its very end. Found while fixing #263 (New chat scrolled away with a long thread) by measuring `.chat-input` against `.nav` in the visual-QC harness: bar at y 792-844, tab bar from 782.
- **Root Cause**: `.chat-input` was `position: sticky; bottom: 0`, which pins to the viewport edge, and nothing told it that the shell adds a 62px fixed bar there. The page is the scroll container, so the sticky offset is measured from the viewport, not from the content area.
- **Solution**: The tab bar's height is one custom property (`--tabbar-h`, Nav.css, 0 on desktop where the nav is a left rail); `.chat-input` pins at `calc(var(--tabbar-h) + env(safe-area-inset-bottom))` on narrow screens. New chat moved into the same bar so it is always in reach.
- **Prevention**: Anything pinned to the viewport bottom must be positioned against the shell's fixed bars, via a shared token, not against 0. Check pinned elements with bounding boxes against the fixed bars in the harness (`?chat=long`); a screenshot at the end of a thread cannot show this.

### 2026-12-15 - Word clouds cut off on phones: a layout for one width drawn into another (#255)
- **Issue**: On a phone, with a long-time reader's data, both Analysis word clouds showed huge words cut off at the edges ("Found Family" at 60px across a ~330px cloud). It came and went; it seemed to vanish after an unrelated deploy.
- **Root Cause**: `useWordCloud@1.3.0` ignores new inputs while a layout is running: its input effect starts with `if (isLoading) return` and does not rerun when the layout ends. `WordCloud` started at a default width of 600 and set the measured width from a `ResizeObserver` a moment later. When the measurement arrived after the layout had started (a race between React's effect task and the next frame), the 600px layout (60px words, 600x360 positions) was drawn into the measured `viewBox` (343x206) and clipped. A width change during the layout (rotating the phone) or new words during the layout did the same. With the counts the API really sends (10 tropes, 20 style tags), rotating just after load reproduced it in 16 of 16 tries with the CPU throttled 4x and 16 of 16 at 6x, but in only 3 of 16 unthrottled (and only when rotating within 50 ms). Cold loads and late data at 360 and 390 px did not reproduce it (0 of 60 tries), so the first-load race is inferred from the code and the issue's screenshots, not reproduced. A cloud first rendered with no words also never got observed (the observer effect had `[]` deps and the container did not exist yet).
- **Solution**: No layout until the width is measured. The hook now lives in an inner `CloudLayout` keyed on width and words, so any change gets a fresh hook that lays out exactly what it was given. Later width changes wait 150 ms to settle, so a drag-resize does not start one uncancellable d3-cloud run per frame. The observer reattaches when the container appears. Tests use a fake hook that freezes its first inputs like the real one.
- **Prevention**: Read a third-party hook's effect guards, not just its options: "recomputes when inputs change" may be false while it is busy. When a component's inputs can change while a slow async computation runs, key the computation on its inputs. Rehearse layout code with a resize partway through and with data arriving late (QC harness: `qc.html?reader=heavy&slow=800#/analysis`).

### 2026-12-15 - The dev MLflow server would not start: it shared the app's database and `alembic_version` table
- **Issue**: `agentic_librarian_mlflow` crash-looped (`restart: always`) with "Detected out-of-date database schema (found version c804d02d6fbb, but expected 7d34483879f0)". `c804d02d6fbb` is the app's multi-user migration, not an MLflow revision. Separately the compose image was the unpinned `ghcr.io/mlflow/mlflow` (the cached `latest` was 3.12.0) while `uv.lock` pins the client at 3.18.1.
- **Root Cause**: The `mlflow` service's backend store was the app database. Both the app and MLflow run Alembic with the default `alembic_version` table, so whichever migrated last overwrote the other's revision, and MLflow refuses to start on a revision it does not know. Its ~70 tables also sit in the app's `public` schema. The unpinned tag meant the server version was whatever happened to be cached.
- **Solution**: MLflow gets its own database (`MLFLOW_DB`, default `mlflow`) on the same server, created by the idempotent one-shot `mlflow-db-init` compose service (it also works on an existing data volume, where `docker-entrypoint-initdb.d` scripts never run). The image is pinned to `ghcr.io/mlflow/mlflow:v3.18.1-full` (the plain `v3.18.1` image has no Postgres driver). The server uses `--artifacts-destination` so host clients upload through it, and `--allowed-hosts` admits `mlflow:5000` from the app container. The old MLflow tables in the app database (Default experiment only, no runs) are left in place.
- **Prevention**: Never point two Alembic-managed schemas at one database without separate version tables; give each tool its own database. Pin service images to the client version in `uv.lock` and bump them together.

### 2026-12-11 - The same ISBN on different books: scouts returned another book and its ISBN was stored unchecked (GH #145, ADR-075)
- **Issue**: 22 `editions.isbn_13` values in prod sit on more than one work (49 works; one ISBN on five). The ISBN is the visible part: the same wrong record also supplied the work's page count, description, genres and extra contributors. Sequels carry their first volume's ISBN (*Beware of Chicken 2*), mirrored titles share one, and unrelated books that share a word are chained together. Found 2026-07-15 by the works-merge dry run, which had treated a shared ISBN as its strongest evidence that two works are one.
- **Root Cause**: Every ISBN comes from `ScoutManager.enrich`, and neither API scout checked that its result was the book asked for. `HardcoverScout._select_hit` searched by title, kept the hits by the same author and took the one with the most readers, so a sequel returned its more-read series opener; with no author match it took the most-read hit of any author. `GoogleBooksScout.search` asked for `maxResults=1` of an unquoted `intitle:<title> inauthor:<author>` query and used that one hit. The merge then did `merged_data["isbn_13"] = merged_data.get("isbn_13") or isbn` with no comparison of titles, and both persist paths stored it. There is no import-column or user-input writer. Found on the live APIs while fixing it: the Hardcover scout stored the FIRST edition of an unordered, mostly translated edition list whenever no edition had exactly the requested format string ("ebook" never equals "Kindle Edition"), which is where foreign ISBNs and page counts came from; and ISBN 9781039452275, which the issue took for book 1's, is filed by Google Books under *Beware of Chicken 2* (its paperback), so it is book 1 that holds the wrong one in prod.
- **Solution**: `scouts/record_guard.judge_record`: a catalog source's record (Hardcover, Google Books) is merged only when it is the book asked for, and is otherwise discarded whole, each source judged on its own, with one WARNING naming the source, the failed check and both titles. Labels (": A Novel", "Collector's Edition", a record's ": Book One of ...") are ignored; study guides, excerpts and sets are never the book; a direct title match (or an alternative title, or a series position) is accepted unless the listed contributors exclude the author; a subtitle-only match is accepted only when the source had no direct match among its results, the record lists the author, the numbers agree and the series data does not point at another volume. Searches drop the Goodreads series parenthetical; selection ranks by the same rule. The ISBN comes only from an English edition in the medium asked for (Hardcover editions filtered and ranked; Google Books by `saleInfo.isEbook`), else it stays blank. `scripts/scout_smoke.py` runs a title list against the live APIs. Existing data: `scripts/repair_shared_isbns.py` blanks every ISBN that is on more than one work (dry run, reviewed report, apply that refuses on drift; runbook `isbn-repair-145.md`).
- **Prevention**: (1) A search result is a candidate, not an answer: compare what came back with what was asked before storing anything that identifies the book. "Most popular by this author" is a ranking for a reader, not for a lookup. (2) An identifier column deserves the same check at the writer that a later consumer would otherwise have to rediscover: the merge gate caught this only because it happened to print titles next to ISBNs. (3) Keep the provenance of an identifier (which record, which title) if it may ever need repair; without it the only safe repair was to blank every member of a group. (4) Rules about what an API returns have to be written from its responses. Two versions of this guard were built from the code and the API documentation and both failed their first live run: the documented `subtitle` field held "Chapters 1-5", searches returned study guides, a Goodreads-style query returned boxed sets, and the edition list was mostly translations. Record real responses as fixtures and keep a live smoke script next to the unit tests. (5) "First element" is not a choice: `editions[0]` of an unordered list stored Polish and German ISBNs for months.

### 2026-12-11 - The Librarian named one book and presented, then saved, another volume of its series (ADR-073)
- **Issue**: First live conversation after pitch memory shipped (PR #186). Asked for retellings, the Librarian's reply recommended Neon Gods, Demon Copperhead and **Cinder**. The rows under the reply were Neon Gods, Demon Copperhead and **Cress (The Lunar Chronicles, #3)**, and the Cress row's stored justification described Cinder. Next turn the reader asked about Cinder by name; the reply was all about Cinder and no row appeared for it. Next turn, "add it to my To Read please": the Librarian saved Cress (linked to the Cress pitch) and five seconds later Cinder (after enriching it; no pitch link, so its card had no reason), and told the reader only that Cinder was added.
- **Root Cause**: Three gaps, each a rule that existed only as prose. (1) `present_recommendations` took a `work_id` and trusted it: a specialist returned the catalog work Cress, the Librarian applied "prefer the FIRST book of a series" in its prose and sent Cress's id. Nothing compared the id with the book being named. (2) The prompts said a book the reader brought up "needs no call", so a reply about one saveable book left no row. (3) `save_to_read(work_id)` also trusted the id: for "it", the Librarian took the only Lunar Chronicles work id it could see (the app note's Cress row), then separately resolved Cinder. A save of a never-presented book had no pitch to take a reason from.
- **Solution**: `RecommendationPick.title`, `save_to_read(title=...)` and `update_suggestion_status(title=...)` are required, and the tools refuse when the title does not name the work (`pitches/title_match.py`, one pure function): `title_mismatch` or `missing_title`, nothing written, the message naming both titles and what to do. Presented items echo the catalog title and authors; the save reply names the catalog title. `save_to_read` takes the reason (`justification`, `because_*`) and, for a book with no pitch, records the pitch itself, so the card has its reason and the book gets a row under the reply. Both Librarian prompts: present the book you name (enrich the other volume first), present a book the reply is substantially about, save exactly what was asked and name every title saved. The app note says its titles are catalog titles and to match by title.
- **Prevention**: (1) When a model passes an id that becomes something the reader sees, make it pass the human-readable name too and check the pair in the tool: a prompt rule cannot stop a swapped id, and the model cannot see its own mistake unless the result echoes what was recorded. (2) A rule that changes WHICH entity is meant ("prefer the first book") needs a matching step that changes the id. (3) Not verified: live model behavior (no live run was made). A title check cannot tell two works with the same title apart, and a model can still repeat the catalog title from a refusal while its prose names another book (ADR-073 residuals). The wrong rows written on 2026-12-11 (the Cress pitch with Cinder's justification, the Cress To Read entry, Cinder's reasonless entry) are data and are not changed by this fix.

### 2026-12-10 - Picks cards showed the whole chat reply as each book's justification (GH #128, ADR-069)
- **Issue**: A pick's "why" on the Picks screen was the Librarian's entire reply — one book's card carried the pitches for the other recommended titles too.
- **Root Cause**: `log_suggestion(work_id, context, justification)` stored any text up to 2000 characters, and nothing told the model what belonged there: the tool description was "Logs a new recommendation to the Suggestions table" and both Librarian prompts said only "log it with 'log_suggestion'". In prod chat (ADK mesh, `AGENT_BACKEND=adk`) the Librarian is the only writer, so the model pasted its reply. This is read from the code and the deploy config; prod rows were not queried. Separately, the one-shot pipeline (CLI `--once`, both backends) logged `candidate_ids[0]` — gather order, not the Critic's choice — with `recommendation[:1000]`, so there the text was multi-book by construction and could sit on a book the Critic never picked. The import worker writes suggestions with no justification and is not involved.
- **Solution**: The docstring of `log_suggestion` now states the contract (one call per book; one or two sentences about that book only) and is the tool description on both backends; both Librarian prompts repeat it. The tool stores no justification longer than 500 characters (NULL, never a truncated prefix), still logs the pick, tells the model to retry, and a retry fills the empty justification. The one-shot Critic returns structured picks and the pipeline logs each with its own rationale, or nothing when the Critic answers in prose.
- **Prevention**: (1) Text a model writes into a column is governed by the tool description; "free text by design" with only a length cap means the model decides what the field is. Say what the field is for and where the user will see it. (2) A test that asserted `mock_log.assert_called_once()` certified the one-shot path while it logged the wrong work with the wrong text — assert the arguments. (3) Not verified: that live models follow the new contract (no live run was made). Existing rows are unchanged.

### 2026-12-09 - Lost trope-creation race aborted the whole persist (and styles duplicated); issue text said "silently dropped link" (GH #137)
- **Issue**: Two enrichments creating the same brand-new trope at once: the loser's `INSERT` violated `tropes.name`. `_safe_standardize`'s bare `except Exception` swallowed the `IntegrityError` and logged "skipping vectorization … (embedding/standardize failed)". The issue assumed the result was a committed work with one link missing. Reproduced on real Postgres with two interleaved connections, the actual result is different: the failed flush rolls back the loser's **entire** transaction, every later `_safe_standardize` call swallows a `PendingRollbackError` (more misleading warnings), and the persist then dies on the first unguarded session use — or at `commit()` if nothing else touches the session (probed directly). So no partial row state was ever committed; the cost was a failed request + Cloud Tasks retry (the deep pass re-pays all its LLM scouts) behind a log line that blamed the embedding API. The same lookup-then-insert gap in `StyleManager.standardize_style` had a worse outcome: `styles` has **no** unique constraint, so both racers succeeded and committed duplicate `(category, name)` rows.
- **Root Cause**: Lookup-then-insert without a guard in `TropeManager.standardize_trope`, `get_or_create_fallback_trope` and `StyleManager.standardize_style` (#95 converted authors/narrators/editions/reading_history but not these), plus an exception handler written for embedding-API failures that also caught database errors it cannot recover from.
- **Solution**: Tropes insert through `insert_or_requery` (SAVEPOINT; on `IntegrityError` re-query by exact name and adopt the winner's row). Styles take `pg_advisory_xact_lock(137, hashtext('<category>|<name>'))` on the create branch and re-check under it. `_safe_standardize` re-raises `SQLAlchemyError`. Persist creates tropes/styles in sorted order within each lock class so two workers do not take these create-locks in opposite orders (ADR-068; other deadlock paths remain, listed there). Scout trope entries with a non-string/blank `trope_name` are dropped before any query (`_valid_tropes`). `test/integration/test_concurrent_trope_links.py` drives the real interleave (winner holds, loser runs on a thread until `pg_stat_activity` shows it blocked, winner commits). Read-only audit: `scripts/audit_concurrent_create.py`.
- **Prevention**: (1) Reproduce a concurrency bug on the real database before designing its repair — here the ticket's mechanism was wrong in the way that mattered most (nothing to repair for tropes; real duplicates for styles, which the ticket did not mention). (2) A broad `except` around code that touches the session is a bug: after any database error the transaction is gone, so "skip and continue" is never what happens. (3) A get-or-create is only as safe as the constraint behind it — check the table has one before copying the pattern. Residuals (not fixed): existing duplicate styles need an operator merge tool before `styles` can get a unique constraint; two workers can still create near-duplicate tropes under different names (each passes the 0.85 similarity check before the other commits).

### 2026-12-09 - `mcp` 2.0 release turned CI red and blocked deploys; nothing pinned versions (PR #167, ADR-066)
- **Issue**: Python CI failed at collection on every PR and on main (47 errors, `ModuleNotFoundError` from `from mcp.server.fastmcp import FastMCP`), with no code change of ours involved. deploy.yml's test gate and `Dockerfile.api` resolved the same way, so no deploy could have gone out either. Nobody noticed until the next PR was opened: the last green main run before it was 2026-07-31, so the breakage window is unknown (anywhere up to ~4 months).
- **Root Cause**: Every automated install path resolved fresh from loose `>=` ranges in `pyproject.toml` (`pip install ".[dev,claude]"` in lint.yml/deploy.yml, `pip install .` in the prod image). `mcp>=1.26.0` started resolving to 2.x, where `mcp.server.fastmcp` no longer exists. The same mechanism had already moved other majors in silently — pandas 2→3 (a `Pandas4Warning` in `etl/cleaning.py`), starlette 0.x→1.x, fastapi to 0.166 — and SQLAlchemy 2.1 (psycopg v3 default) surfaced in the same fix. A second, quieter form showed up while locking: dropping the unused `fastmcp` dependency let the resolver pick a newer `httpx`, which silently backtracked `firebase-admin` from 7.8.0 to 6.8.0.
- **Solution**: #167 migrated to mcp 2.x (`FastMCP` → `MCPServer`) and capped `mcp>=2,<3`, `sqlalchemy<2.1`. ADR-066 then removed the mechanism: a committed `uv.lock` is the only thing CI, the deploy gate, the prod image and the dev image install (`uv sync --locked`), and CI fails if the lock is stale against `pyproject.toml`.
- **Prevention**: A dependency release can no longer change what runs; upgrades are a reviewed diff of `uv.lock` (`uv lock --upgrade-package <name>`), tested by CI before prod sees them. Lessons: (1) a version range is a request to be surprised later — pin the resolved set, keep ranges only as intent; (2) a repo with no pushes has no CI signal, so "green last time" says nothing about today's resolve; (3) when removing or adding a dependency, diff the resolved set, not just the manifest — the resolver may move unrelated packages across majors.

### 2026-07-14 - Libby CSV import skips every row as `bad_date`
- **Issue**: A user imported a Libby reading-history export (432 rows, timestamp column mapped to date completed) and every single row was skipped with `skip_reason=bad_date`.
- **Root Cause**: Libby's timestamp format is `October 14, 2017 0:34` (month name + naive local time, non-zero-padded hour); `imports/parsing._parse_date` only accepted `%Y/%m/%d`, `%Y-%m-%d`, `%m/%d/%Y`. NOT a regression from the Phase 6.3b timestamptz switch — parsing.py was untouched since the original bulk import (#55); this CSV shape never worked. No timezone handling needed: the export's time-of-day is discarded, only the calendar date is kept.
- **Solution**: Extended `_parse_date`'s explicit format list with datetime-bearing and month-name formats (`%B/%b %d, %Y [%H:%M]`, `%m/%d/%Y %H:%M`, ISO datetime). Verified by replaying the real user CSV through parse+bucket: 432/432 rows → history, 0 bad_date.
- **Prevention**: When adding a CSV source, run a real export through the parse→bucket path (blank lines, date format, header sniffing) before calling it supported. Keep `_parse_date` an explicit deterministic format list (no dateutil guessing — ambiguous day/month orders).

### 2026-07-06 - New users hit `Error 400: redirect_uri_mismatch` on Google sign-in (regression from #78)
- **Issue**: A brand-new user could not sign in with Google — Google returned **`Error 400: redirect_uri_mismatch`** ("the app sent an invalid request … the redirect URI needs to be registered in the Google Cloud Console"). The offending `redirect_uri` (from the user's screenshot) was `https://librarian-api-388776616965.us-central1.run.app/__/auth/handler?flowName=GeneralOAuthFlow`. **Existing** beta users were unaffected.
- **Root Cause**: The **#78 same-origin auth fix** (PR #85, `4fa31b1`, live on `main`) sets `authDomain = window.location.host` at runtime (`frontend/src/auth/authDomain.ts`). Firebase builds its Google sign-in `redirect_uri` as `https://{authDomain}/__/auth/handler`, so the redirect URI is now **the app's own serving host** instead of `agentic-librarian-prod.firebaseapp.com`. That serving-host handler was **never added to the Web OAuth 2.0 client's Authorized redirect URIs** in GCP Console → Google rejects it. Compounding factor: Cloud Run exposes the service on **two** hostnames — the legacy `librarian-api-hnucndzntq-uc.a.run.app` and the newer project-number form `librarian-api-388776616965.us-central1.run.app` — and `authDomain = window.location.host` produces *whichever one the browser loaded*, so both must be registered. Only **new** users hit it because existing users already completed the Google grant before #78 and hold live Firebase sessions, so they never re-run `GeneralOAuthFlow` against Google's OAuth endpoint. The #78 rollout runbook and bug entry both **wrongly asserted "No Google OAuth client edits"**, conflating Firebase **Authorized domains** (governs which domains the SDK operates on — was updated) with the GCP OAuth client's **Authorized redirect URIs** (governs which `redirect_uri` Google accepts — was NOT updated). This is what produces `redirect_uri_mismatch`.
- **Solution**: In GCP Console → APIs & Services → Credentials → the **Web** OAuth 2.0 Client (project `agentic-librarian-prod`), add to **Authorized redirect URIs**: `https://librarian-api-388776616965.us-central1.run.app/__/auth/handler` **and** `https://librarian-api-hnucndzntq-uc.a.run.app/__/auth/handler`; and to **Authorized JavaScript origins** the two origins `https://librarian-api-388776616965.us-central1.run.app` and `https://librarian-api-hnucndzntq-uc.a.run.app`. Config-only, no redeploy, effective within minutes. Keeps the #78 Safari fix intact (reverting #78 would also fix new-user sign-in but reintroduce the Safari-mobile bug). *(Operator applying on GCP 2026-07-06.)*
- **Prevention**: With `authDomain = window.location.host`, **every hostname the app is served on must have its `/__/auth/handler` registered as an Authorized redirect URI** — and Cloud Run gives you at least two hostnames by default, so any new alias/custom domain re-breaks new-user sign-in until registered. Durable fix = pin users to a **single canonical host** (custom domain, GH #79), served same-origin, and register only that one handler. Until then, "register the handler for every serving hostname" is a **required** step in the auth rollout runbook (corrected in `docs/runbooks/safari-auth-fix-rollout.md`). Note: registered `redirect_uri` is a *Google OAuth client* setting, distinct from Firebase *Authorized domains* — updating one does not update the other.

### 2026-07-02 - deploy.yml still pins `--memory=512Mi` — every deploy reverts the prod OOM fix (RESOLVED 2026-07-12, GH #89 / PR #120)
- **Issue**: The 2026-06-23 OOM remediation (ADR-051) raised the live Cloud Run service to 2Gi via gcloud only; `deploy.yml` was never updated and still deploys `--memory=512Mi`. Deploys have shipped since (#73/#76/#85/#86), so prod is very likely back at 512Mi and re-armed for the deep-enrichment OOM storm.
- **Root Cause**: Config drift — a live-infra fix applied by hand and not codified in the workflow. Same class: `infra/08-cloud-tasks.sh` still creates the enrich queue with default (1000-concurrent) dispatch, so an environment rebuild resurrects the storm config.
- **Solution**: RESOLVED — PR #120 (Phase 6.1 hotfixes, merged 2026-07-12, `626136c`): deploy.yml now deploys `--memory=2Gi` and `infra/08-cloud-tasks.sh` pins the enrich queue to `--max-concurrent-dispatches=4 --max-dispatches-per-second=5`. GH #89 closed 2026-07-12.
- **Prevention**: Any manual `gcloud` fix to the live service/queues must be codified in deploy.yml / `infra/` in the same sitting — the deploy pipeline re-asserts whatever the workflow says on every merge.

### 2026-07-02 - Re-persisting an existing Work silently drops contributors + creates orphan Authors (OPEN, GH #96)
- **Issue**: Deep-enrichment passes and re-imports on an *existing* work never link newly discovered co-authors/narrators; the freshly created `Author` rows persist as orphans in the shared catalog.
- **Root Cause**: `etl/persist.py` builds `WorkContributor(author=..., role=...)` for every row but only attaches them to the Work in the new-work branch. Under SQLAlchemy 2.0 (backref save-update cascade removed) the dangling objects are **silently not flushed**. Verified empirically: `test/integration/test_two_phase_deep.py` emits `SAWarning: Object of type <WorkContributor> not in session … will not proceed` at persist.py:197.
- **Solution**: OPEN — GH #96: in the existing-work branch, diff desired contributors against `work.contributors` and attach the missing ones; build link objects only after the work lookup.
- **Prevention**: Treat `SAWarning` as an error in the test config — this class of silent-non-flush bug prints a warning that scrolls past unnoticed.

### 2026-06-26 - Safari mobile can't load app: Firebase Auth "missing initial state" (#78)
- **Issue**: A user on Safari mobile saw "Unable to process request due to missing initial state. This may happen if browser sessionStorage is inaccessible or accidentally cleared … signInWithRedirect in a storage-partitioned browser environment." The app would not load.
- **Root Cause**: **Storage partitioning**, not a sign-in code bug. The Firebase SDK loads its OAuth helper from `https://{authDomain}/__/auth/{handler,iframe}`; `authDomain` = `agentic-librarian-prod.firebaseapp.com` while the app is served same-origin from Cloud Run (`librarian-api-….run.app`) — a **different registrable domain**. The helper stashes the OAuth "initial state" in `sessionStorage` on the `firebaseapp.com` origin; Safari ITP treats that as third-party and isolates it, so the state is missing on return. The message names `signInWithRedirect` even though the code calls `signInWithPopup` because Safari/iOS proactively initialize the redirect/iframe path (`_shouldInitProactively`), so popup↔redirect swaps do NOT fix it. Industry-wide (Firefox TCP, Chrome Privacy Sandbox), not Safari-only.
- **Solution**: Serve Firebase's `/__/auth/*` helper **same-origin** via a FastAPI reverse-proxy (`api/firebase_auth_proxy.py` → `{FIREBASE_AUTH_UPSTREAM}`, default `agentic-librarian-prod.firebaseapp.com`) and set `authDomain = window.location.host` at runtime so the helper's `sessionStorage` is first-party. ⚠️ **This assumed "No Google OAuth client edits (registered `redirect_uri` stays on `firebaseapp.com`)" — that was WRONG and caused the 2026-07-06 `redirect_uri_mismatch` regression:** `authDomain = window.location.host` moves `redirect_uri` onto the serving host, which MUST be registered in the OAuth client (see the 2026-07-06 entry). No pipeline change. ADR-055; spec `docs/superpowers/specs/2026-06-26-safari-mobile-auth-fix-design.md`. Future evolution (custom domain / Firebase Hosting) = #79. **RESOLVED — PR #85 (`4fa31b1`) merged + DEPLOYED 2026-06-26; prod proxy verified live (`GET /__/auth/iframe.js` → 200 `text/javascript`, served first-party).**
- **Prevention**: Whenever the app origin differs from `authDomain`'s registrable domain, browser storage partitioning breaks the OAuth handshake. Keep the Firebase auth helper **same-origin** with the app (proxy it, or use Firebase Hosting). There is no client-only workaround — you can't defeat partitioning from JS. Watch for this to spread from Safari to Chrome/Firefox.

### 2026-06-25 - check_availability db_integration tests fail in CI with DetachedInstanceError (RESOLVED, PR #73)
- **Issue**: Two `@pytest.mark.db_integration` tests for the new `check_availability` MCP tool passed locally (as SKIP — no Postgres) but **failed in CI**: `sqlalchemy.orm.exc.DetachedInstanceError: Instance <User ...> is not bound to a Session; attribute refresh operation cannot proceed`.
- **Root Cause**: The test seeded a `User` inside `with manager.get_session() as session:`, called `session.commit()` (which **expires all attributes** under SQLAlchemy's default `expire_on_commit=True`), let the `with` block close the session, then accessed `user.id` in `as_user(user.id)` AFTER the block — a refresh on a now-detached instance. It only surfaced in CI because db_integration tests auto-skip locally (no DB), so CI is their first real run.
- **Solution**: Capture the scalar BEFORE the session closes — `user_id = user.id` inside the `with` block (the id is an explicit `uuid4()`, available pre-commit), then use the plain `user_id` in `as_user(...)`. Fixed in PR #73 (`0ba9b58`).
- **Prevention**: In any db_integration test, don't access ORM attributes after the `get_session()` block — capture ids/scalars inside it. Remember db_integration tests SKIP locally → mentally run them as if the DB exists, and where a code path is DB-free (e.g. an input-validation guard that returns before any session), un-gate that test from the `db_integration` marker so it runs locally. See memory `db-integration-tests-ci-only`.

### 2026-06-24 - Fallback-trope prune via `justification IS NULL` deletes REAL tropes (RESOLVED, PR #69)
- **Issue**: The one-time `--prune-fallbacks` from PR #67 (identifies fallbacks by `work_tropes.justification IS NULL`) was over-deleting. A prod **dry-run** flagged genuine narrative tropes for deletion — `The Dark Night of the Soul`, `Mirror / Shadow Self`, `Unknown Heritage / Mysterious Origins`, `Myth-Busting Quest`. Caught before any `--apply`.
- **Root Cause**: `justification` is NOT a reliable real-vs-fallback signal. Many *real* scout tropes have NULL justification — they are **semantic-collapse "attractor" canonicals** (`standardize_trope`'s 0.85 cosine match funnels many books' distinct scout tropes onto ~14 shared rows; ~105 works share `The Dark Night of the Soul`), and the per-book justification isn't carried onto the link when a scout trope is matched to an existing canonical. So `justification IS NULL` conflates real tropes with genre/mood fallbacks. The `trope_audit.py` rollup that drove the #65 numbers over-counted fallbacks for the same reason.
- **Solution**: PR #69 — distinguish by **genre/mood membership by name**, not justification: a `work_tropes` link is a fallback iff `clean_trope_name(name)` is a non-empty subset of the work's case-folded `{genres ∪ moods}`; prune only on works that retain ≥1 genuine trope. A narrative trope is never a subset of the work's genres/moods, so it can't be deleted. Corrected dry-run: ~394 links across 123 works, all genres/moods, zero narrative tropes. `justification` removed from the prune entirely. (ADR-052.)
- **Prevention**: Don't treat a sometimes-populated column as a reliable class label — verify the distinguisher against real data (a dry-run preview) before a destructive backfill. The underlying attractor-trope issue is filed separately as GH #70 (enhancement).

### 2026-06-23 - Bulk import leaves a genre/mood-as-trope fallback layer that single-pass enrichment doesn't (RESOLVED 2026-06-23, PR #67)
- **Issue**: A new user's imported books show many more "genre-as-trope" chips than the original catalog. Audit (`scripts/trope_audit.py` against prod, branch `feat/import_auditing`): the 2026-06-23 import (114 `created` works) averages **7.58** genre/mood fallback tropes/work vs **1.01** for the rest of the catalog, while real (scout) tropes are healthy in both (avg 7.36 vs 9.19; 120/122 import works have real tropes). So enrichment did NOT fail or come back thin — it's an excess of fallback rows. DB distinguisher: `work_tropes.justification` (scout tropes set it; genre/mood fallbacks leave it NULL).
- **Root Cause**: Tropes persist as `if enriched_tropes … else <write genres|moods as fallback tropes>` (`etl/persist.py` ~L310/L334) — a single persist writes EITHER real OR fallback. The **two-phase import** runs persist twice: the FAST pass (API scouts, no trope scout) hits the `else` and writes a genre/mood fallback layer; the DEEP pass then ADDS the real scout tropes (the `if` branch) WITHOUT removing the fallbacks, so imported works carry both. The original 330-book catalog was built **single-pass** (full scout manager in one persist, pre-Stage-3 two-phase), so its real tropes took the `if` branch and the fallback `else` never fired → ~0–1 fallback/work. (NOT the Cloud-Tasks OOM — enrichment succeeded; NOT Gemini-vs-Opus — the scout returned 6–10 real tropes/book. The `clean_tags` genre/mood backfill only touches `Work.genres/moods`, not `work_tropes`, and `clean_catalog --tropes` is non-destructive — neither explains the gap.)
- **Solution**: RESOLVED — backend bench, **PR #67** (`50b2578`), "Shape B": the FAST pass opts out of writing throwaway fallbacks rather than write-then-delete. `persist_enriched_work` gained a `write_fallback_tropes` flag (default True); `enrich_fast` passes `False`, so the deep pass is the single authoritative trope write and the fallback `else` fires only when a work has no real trope yet. Single-pass/one-shot callers (`mcp/server.py`, `orchestration/assets.py`) are unchanged. Existing pollution is cleaned by a one-time `scripts/clean_catalog.py --prune-fallbacks` (deletes `justification IS NULL` `work_tropes` on works that also have ≥1 real trope; `is_prod_url`/`--yes` guards; idempotent) — **operator still runs this on prod** to clean the recent import's rows. Works with NO real tropes keep their fallbacks as the stopgap, so the genre/mood matching-signal refactor stays deferred (see the work-representation gap). Investigation tool: `scripts/trope_audit.py` on `main` (PR #66) — re-run to confirm the prune. (Chose the fast-pass-opt-out over candidate "delete-on-deep-pass" / the full representation refactor.) **⚠️ Correction (2026-06-24): the `justification IS NULL` prune criterion described here was unsafe and was replaced — see the 2026-06-24 bug entry and PR #69. The Shape-B persist fix stands; only the prune distinguisher changed (to genre/mood membership).**
- **Prevention**: When a persist path runs in multiple passes (fast/deep), the `if/else` fallback branch can fire on an early pass and leave artifacts a later pass never cleans up — two-phase enrichment is NOT equivalent to single-pass for the fallback layer. Audit real-vs-fallback via `work_tropes.justification`.

### 2026-06-17 - CD: push-to-main stopped auto-triggering Deploy to Cloud Run (RESOLVED 2026-06-22)
- **Issue**: After PR #49 (`3e47830`, 2026-06-15) auto-deployed, the next 5 merges to `main` (#50–#54,
  all touching `src/`/`frontend/`) produced NO push-triggered workflow runs at all — neither Deploy nor
  Python CI on push — so #50–#54 were merged but not deployed (prod stayed on the #49 image).
- **Root Cause** (CONFIRMED 2026-06-22 via commit inspection): self-inflicted `[skip ci]`, **leaked
  through squash-merge**. Each feature's `docs(spec)`/`docs(plan)` commits were intentionally tagged
  `[skip ci]` (docs shouldn't deploy). On **squash-merge**, GitHub concatenates every squashed commit's
  subject into the merge commit **body**, so the squash commits for #50–#54 literally contained
  `[skip ci]` in their bodies. GitHub honors `[skip ci]` **anywhere in the HEAD commit message**, so it
  skipped ALL workflows (Deploy + CI) for those pushes. The timeline confirms it: `#49` (no `[skip ci]`
  bullet) deployed; `#50–#54` (every squash body carries `[skip ci]` docs bullets) were skipped; `#55`
  (its spec/plan were committed WITHOUT `[skip ci]`) deployed cleanly and the "anomaly" vanished. It was
  never a GitHub-side glitch — the `[skip ci]` context was lost in a conversation compaction, so it got
  misfiled as unexplained.
- **Solution**: nothing to fix in the pipeline — it behaved exactly as designed. Recovery for an
  already-merged-but-skipped commit = manual `workflow_dispatch` of "Deploy to Cloud Run" on `main` (as
  done for `3d2dafe`, run 27723605516).
- **Prevention** (future merges — do NOT let `[skip ci]` reach a deployable squash-merge body):
  1. ~~At squash-merge, **edit the squash commit message** in GitHub's merge dialog and delete the
     `* …[skip ci]` bullets before confirming.~~ **DURABLE FIX APPLIED 2026-07-12 (GH #90):** repo
     setting changed to squash title = PR title, squash message = blank — commit bodies no longer
     enter the merge commit, so nothing can leak. Verified by the Phase 6.1 PR's own squash-merge
     auto-deploying.
  2. Don't put `[skip ci]` in commit **subjects** that will be squashed into a deploying merge; reserve
     `[skip ci]` for standalone docs-only **direct-to-main** commits (e.g. `9aeef38`, `e2602b9`), whose
     own subject carries it intentionally.
  3. Prefer a path-filter / docs-only branch convention to gate deploys instead of `[skip ci]`.
  4. After any merge to `main`, glance at the Actions tab to confirm **Deploy actually fired**.

### 2026-02-06 - Fragile Year Extraction in Metadata Scout
- **Issue**: `original_publication_year` extraction failed for common date formats (e.g., "January 2023", "2023/01/01"), defaulting to `None`.
- **Root Cause**: Manual string splitting `split("-")[0]` only handled "YYYY-MM-DD" format.
- **Solution**: Implemented regex-based `_extract_year` helper in `MultiSourceScout` to find the first 4-digit sequence in the input string.
- **Prevention**: Use robust parsing (regex) for external API data and maintain unit tests covering multiple date formats.

### 2026-02-17 - Ruff E722 Bare Except Clauses
- **Issue**: Bare `except:` clauses in `search_strategies.py` triggered Ruff E722 and violated the project's "No Broad Except-Pass" mandate.
- **Root Cause**: Generic exception handling used for JSON parsing failures.
- **Solution**: Replaced bare `except:` with `except json.JSONDecodeError as e:` and added warning prints for visibility into failures.
- **Prevention**: Use specific exception types when possible and always include error logging/printing in catch blocks to maintain visibility of failures.

### 2026-02-17 - Environment/Syntax Mismatch (Python 3.9 vs 3.12)
- **Issue**: `TypeError` on union type hints (`|`) and `ImportError` on `datetime.UTC`.
- **Root Cause**: Tooling was defaulting to system Python 3.9 instead of the project's Conda environment (Python 3.12).
- **Solution**: Explicitly targeted the environment binary (`.../.conda/envs/agentic_librarian/python.exe`) for all test runs and verified 3.12 compatibility.
- **Prevention**: Always use the full path to the environment's python executable or ensure `conda run -n` is correctly resolving the local binary.

### 2026-02-17 - Module-Level DB Initialization Crash in CI
- **Issue**: Github CI failed during test collection with `ValueError: Database credentials not found`.
- **Root Cause**: `DatabaseManager` was validating credentials in `__init__`, and `mcp/server.py` was instantiating a global manager at the module level. This caused crashes on import in any environment without a live DB.
- **Solution**: Implemented lazy initialization in `DatabaseManager`. Engine and SessionFactory creation are now deferred until the first session request.
- **Prevention**: Avoid heavy side effects (network, FS, cred validation) in `__init__` for global service managers.

### 2026-02-18 - In-Memory Vector Similarity Bottleneck (PR #12 Review)
- **Issue**: `StyleManager` and `TropeManager` loaded all entities into memory for similarity calculations, causing a scalability risk.
- **Root Cause**: Reliance on `numpy` for cosine similarity instead of leveraging database-native `pgvector` operators.
- **Solution**: Refactored `find_similar_style` and `find_similar_trope` to use SQLAlchemy with `pgvector`'s `cosine_distance` operator at the SQL level.
- **Prevention**: Prioritize database-level operations for large-scale vector or relational filtering.

### 2026-02-18 - N+1 Queries in Librarian Agent Tools (PR #12 Review)
- **Issue**: `get_unacted_suggestions` and `search_internal_database` were triggering multiple database round-trips for each item in the result set.
- **Root Cause**: Accessing linked relationships (work contributors, tropes, styles) inside loops without eager loading.
- **Solution**: Implemented `joinedload` and `selectinload` to fetch all required relationships in the primary query.
- **Prevention**: Use SQLAlchemy `options` for eager loading in all tool/API endpoints that return lists of objects with relationships.

### 2026-02-18 - Style Integrity Issue: Attribute Blocking
- **Issue**: One author/work could not have multiple attributes associated with the same Style record (e.g. 'pacing' and 'tone').
- **Root Cause**: `attribute_type` was not part of the primary key in Style link tables, causing unique constraint violations.
- **Solution**: Updated `AuthorStyle`, `NarratorStyle`, and `WorkStyle` models to include `attribute_type` in the composite primary key.
- **Prevention**: Ensure that all identifying metadata for a relationship is included in the primary key or unique constraints.

### 2026-02-18 - Memory Leak in Cached Embedding Methods (Ruff B019)
- **Issue**: Using `@lru_cache` on class methods in `StyleManager` and `TropeManager` created strong references to `self`, preventing garbage collection of instances.
- **Root Cause**: Instance-bound methods in a global or long-lived cache prevent the instance from being freed.
- **Solution**: Moved the cached logic to module-level helper functions (`_get_cached_embedding`) that take the client and parameters as arguments, decoupling the cache from the class instance.
- **Prevention**: Never use `@lru_cache` on methods of classes that are instantiated frequently; use module-level helpers or `cached_property` instead.

### 2026-05-30 - Live LLM Scouts: Wrong Model + Fragile Grounded-Response Parsing (ENV-015)
- **Issue**: First live run of the enrichment scouts failed: (a) `gemini-2.0-flash` returned `429 RESOURCE_EXHAUSTED` (free-tier limit 0); (b) with search grounding on, `gemini-2.5-flash-lite` returns variable shapes — clean ```json```, prose-wrapped JSON, or an empty `response.text` with the answer only in the candidate parts — so JSON extraction produced empty styles/tropes or crashed on `None.strip()`.
- **Root Cause**: `gemini-2.0-flash` is no longer free-tier (current models per Context7: `gemini-2.5-flash-lite` / `gemini-2.5-flash` / `gemini-3-flash-preview`). The scouts assumed `response.text` is always a single clean JSON string; grounded responses split content across parts and add prose. Never exercised live (no Docker on the prior machine).
- **Solution**: Made the model configurable via `GEMINI_MODEL` (default `gemini-2.5-flash-lite`). **Kept grounding ON** — it is essential so recent books outside the training data are searched rather than hallucinated (e.g. "Between Two Fires" by Christopher Buehlman triggered real `web_search_queries`). Added robust parsing: `_extract_text` falls back to concatenating candidate parts when `response.text` is empty, and `_safe_extract_json` extracts the JSON payload from code fences or surrounding prose. Live `api_dependent` smoke test passes with grounding ON.
- **Prevention**: Treat LLM output as semi-structured — extract from parts and locate the JSON block; never assume `response.text` is clean JSON. Keep an `api_dependent` test exercising grounding. Pin models to current, quota-available IDs.

### 2026-05-31 - Audiobook ETL path non-deterministic in Flow 1 smoke; physical-book path also fails when free-tier daily quota is exhausted
- **Issue**: The Flow 1 smoke test (`test_flow1_etl_live.py`) is non-deterministic under the Gemini free-tier quota constraint. Adding a second audiobook row caused immediate `429 RESOURCE_EXHAUSTED` failures. After reverting to the single physical-book row, the test passed on the first run of the day (confirmed) but failed on repeated runs once the 20 req/day quota for `gemini-2.5-flash-lite` was depleted by the session's earlier test iterations. Even the physical-book path fires 2 LLM calls (StyleScout author style, LLMTropeScout) per row.
- **Root Cause**: The free-tier Gemini quota (20 generate_content requests/day per project per model) is shared across all LLM scout calls in the entire project. Each full physical-book enrichment consumes ~2 LLM calls; each audiobook row consumes 4+. After ~10 enrichments in a day, the quota is exhausted. The `api_dependent` smoke test is designed to run with real API keys, but the free-tier quota makes it non-deterministic after the first few runs of a session.
- **Solution**: Reverted the smoke CSV to the single physical-book row. The test passes reliably on a fresh quota day. Audiobook path is excluded from the smoke per scope rule.
- **Prevention**: (a) Upgrade to a paid Gemini tier. (b) For CI, skip `api_dependent` tests (they are already excluded via marker). (c) For local runs, limit to one execution per day or mock the LLM calls in a separate fixture-driven test. See issues.md REC-017.

### 2026-05-31 - Flow 1 MLflow 403 (DNS-rebinding protection) in pytest
- **Issue**: First run of `test_flow1_etl_live.py` failed with `MlflowException: API request to endpoint /api/2.0/mlflow/experiments/get-by-name failed with error code 403 != 200. Response body: 'Invalid Host header - possible DNS rebinding attack detected'`. The `enriched_metadata` asset calls `mlflow.set_experiment()` which POSTs to `http://mlflow:5000`; the MLflow server rejected the request because the `Host: mlflow:5000` header is not on its allowed-origins list (DNS-rebinding protection is on by default).
- **Root Cause**: The Compose MLflow server is configured with `--host 0.0.0.0` but does not set `--expose-hostname` or an allowlist for the `mlflow` Docker DNS name. When pytest runs inside the `agentic_librarian_app` container, `MLFLOW_TRACKING_URI=http://mlflow:5000` is inherited from the container environment, but the MLflow server rejects that hostname.
- **Solution**: Added a `local_mlflow_tracking` autouse fixture in `test_flow1_etl_live.py` that overrides `MLFLOW_TRACKING_URI` to a local `tmp_path` file store for the duration of the test. This avoids the network call entirely and keeps the test isolated from the shared tracking server.
- **Prevention**: Integration tests should always override `MLFLOW_TRACKING_URI` to a local file store via a fixture. Do not rely on the compose-network MLflow server being reachable from test code.

### 2026-05-31 - get_work_details Crash on Non-UUID work_id (Spec 2 live run)
- **Issue**: A live Librarian→Explorer run crashed with `psycopg2.errors.InvalidTextRepresentation: invalid input syntax for type uuid: "the daughters war"`. The Critic called `get_work_details(work_id=<title>)` for a web-discovered book (no DB id); the unguarded `WHERE works.id = '...'::UUID` cast raised and propagated, killing the run.
- **Root Cause**: `get_work_details` assumed `work_id` is always a valid UUID. Web-discovered candidates have no DB row, so an agent may pass a title. The error was uncaught (unlike `log_suggestion`/`update_suggestion_status`, which wrap in try/except).
- **Solution**: Validate `work_id` as a UUID at the top of `get_work_details`; return `{}` on a non-UUID before any DB access. Added a unit test.
- **Prevention**: UUID-keyed MCP tools must validate input and degrade gracefully — an agent passing a bad id must never crash the run. Proper handling of web-discovered candidates (resolve / enrich) is Spec 4 (see issues.md REC-016).

### 2026-06-05 - split_authors silently misaligned on non-default index (PR #32 review)
- **Issue**: Beyond the InvalidIndexError fixed in PR #32, `split_authors` had a latent silent-corruption bug: on any non-default input index (e.g. a filtered frame) the Author_X columns misaligned — NaN authors on real rows plus phantom rows.
- **Root Cause**: `pd.DataFrame(author_lists.tolist())` discards the input index (fresh RangeIndex), and `pd.concat(..., axis=1)` aligns by index *label*, not position. It only worked when df happened to have a clean 0..n RangeIndex.
- **Solution**: Build the split frame on the input's index: `pd.DataFrame(author_lists.tolist(), index=df.index)`. Regression test `test_split_authors_preserves_nondefault_index`.
- **Prevention**: Any `pd.concat(axis=1)` of a derived frame must construct that frame with `index=df.index` (or use `.str.split(expand=True)`, which preserves it — `split_narrators` was already safe). Watch for `.tolist()`/`.values` between an apply and a concat: both drop the index.

### 2026-06-10 - Frontend rejection-path test fails as "unhandled error" — the mock setup leaks, not the component (Lift 2 Stage 3, PR #45)
- **Issue**: `AddBookView.test.tsx`'s "shows an error when the book is not found" test failed in vitest 4: the rejected `Error` was reported at its `new Error(...)` creation site (vitest's global unhandled-error handler) even though the component's `try/catch` handled it and the error-message assertion actually passed. Which test gets blamed is non-deterministic.
- **Root Cause**: A **persistent** `mockResolvedValue(...)` set in `beforeEach`, then **overridden** by a **persistent** `mockRejectedValue(...)` in one test, leaves a rejected promise vitest flags as unhandled (vitest-dev/vitest#1692). It is NOT a component bug — two prior attempts to "fix the `onSubmit` handler" (a `setTimeout(...).then().catch()` hack and a clean `async/await try/catch`) failed identically. A `window.reportError = () => {}` stub in `setup.ts` did NOT fix it, disproving a plausible-sounding "React 19 routes caught errors through `reportError`" theory.
- **Solution**: Use the single-use `mockResolvedValueOnce` / `mockRejectedValueOnce` variants so each mocked value is consumed exactly once and nothing lingers; drop the persistent default from `beforeEach` and set the value per-test. Isolated repro confirmed: persistent resolve→reject override fails; Once-variants pass for every rejection style.
- **Prevention**: In RTL + vitest tests, never alternate **persistent** `mockResolvedValue`/`mockRejectedValue` on the same mock across tests — use the `...Once` variants. When a test fails with the raw error reported at its creation site and no assertion mismatch, suspect a leaked promise from mock setup, not the component. Verify a proposed root cause (e.g. by applying the stub) before trusting it — a confident, wrong diagnosis cost the most time here. (Companion gotcha: `App.test.tsx` must `vi.mock` every view module, or the real view's `client.ts`→`firebase.ts` `getAuth()` throws `auth/invalid-api-key` at import and the whole suite fails to load — add a `vi.mock('./views/X', ...)` whenever you add a view to `App.tsx`.)

### 2026-06-05 - Conversational Librarian "can't access reading history" — AgentDefinition.tools scopes but does not GRANT permission
- **Issue**: First live `librarian` CLI test (PR #33): asked for a recommendation, the Librarian replied "I don't have access to your reading history" and asked clarifying questions instead. Data was fine (331 reading_history rows; `get_user_trope_preferences` returned a rich profile when called directly).
- **Root Cause**: In the Claude conversational mesh (ADR-045), specialist tools were listed only in each subagent's `AgentDefinition.tools`. In the Claude Agent SDK that list only **scopes** which tools a subagent may use — **permission** is governed by the session-level `ClaudeAgentOptions.allowed_tools`, which deliberately whitelisted just `Task` + the 4 feedback tools. Live probe confirmed: the analyst subagent attempted its tool and was permission-denied; the Librarian's direct attempt was denied too; the model misread the denial as a missing capability. (Subagent MCP-server visibility itself works — the REC-019-style open item from PR #33 is resolved positive.) Secondary find: the current SDK names the delegation block `Agent` (not `Task`), so delegations were traced as `tool: Agent` instead of `agent: <name>`.
- **Solution**: Session `allowed_tools` now permits the whole mesh (`["Task", "Agent", *LIBRARIAN_TOOL_NAMES, "WebSearch"]`); per-subagent scoping via `AgentDefinition.tools` is unchanged. `_emit_block_event` maps both `Task` and `Agent` blocks to `("agent", subagent_type)`. Live re-probe: `agent: analyst` fired, the tool ran, and the Librarian returned the user's actual 20-trope profile.
- **Prevention**: Treat `allowed_tools` as the PERMISSION layer and `AgentDefinition.tools` as the SCOPING layer — every tool any subagent needs must also be session-allowed. A "tool requires permission" denial inside an agent presents to the model as a capability gap ("I can't access X") — when an agent claims it lacks access to something that exists, check the permission layer before the data layer. Event-trace transcripts (`.chat_logs/`) made this diagnosable in minutes — keep recording.

### 2026-06-25 - /analysis 500'd in CI: invalid GOOGLE_SEARCH_API_KEY → unhandled anchor-embed error
- **Issue**: PR #74's Python CI failed — all 5 `test/integration/test_analysis_api.py` tests (including the empty-shelf one) got 500s from `GET /analysis`. Everything passed locally.
- **Root Cause**: CI sets an **invalid** `GOOGLE_SEARCH_API_KEY` (not absent). So `default_embedder()` returned a live embedder; embedding the style radar's bipolar anchors then raised `google.genai ClientError 400 API_KEY_INVALID`, which was unhandled and propagated as a 500. The degrade path was coded only for "no key" (embedder is `None`), not "key present but failing" — and anchors were embedded even for an empty shelf. The spec required this degrade but it was never implemented; `db_integration` tests **skip locally** (no Postgres), so it surfaced for the first time in CI.
- **Solution** (`079564f`): `aggregate_radar` collects scorable styles first (skips embedding entirely when there are none) and wraps the anchor fetch in `try/except` → any embed failure logs a warning and degrades the radar to all-null (HTTP 200, radar hidden client-side). The anchor cache is published only on full success, so a transient failure retries cleanly. Added a unit test for the raising-embedder path.
- **Prevention**: Guard the **embed call itself**; don't branch on key *presence* — "no key" ≠ "invalid key". For any "never break the page" surface, the external-call failure path needs its own test. Remember `db_integration` only runs in CI (no local Postgres), so broken DB-test/endpoint setup fails for the first time there — see memory `db-integration-tests-ci-only`.

### 2026-06-26 - Word cloud: useWordCloud ignores `random`; unstable hook inputs cause an infinite re-layout loop + theme-toggle reshuffle
- **Issue**: Building the new word cloud (#83) on `@isoterik/react-word-cloud`'s `useWordCloud` hook: (a) a seeded PRNG passed as `random` did nothing — the cloud re-packed differently across layout runs; (b) trying to "reset" it with a fresh `random` each render threw React's **"Maximum update depth exceeded"** (infinite loop); and the cloud **reshuffled on every theme toggle**.
- **Root Cause**: Two coupled issues. (1) `useWordCloud@1.3.0` **does not forward a `random` option** — its arg destructure (`dist/react-word-cloud.es.js` ~L957) and the `finalConfig` it passes to `computeWords` (~L1011) both omit `random`, even though `WordCloudConfig` *types* it and `computeWords` *would* honour it (`layout.random(...)`). So the seed was dead code; placement fell back to `Math.random`. (2) The hook re-runs its layout effect whenever an **input identity** changes. Inline `words.map(...)` / inline `fontSize`+`rotate` accessors / a fresh `random` each render → layout re-fires every render → setState → re-render → (with a fresh `random`) infinite loop; and with `Math.random` placement reshuffled on any re-render, e.g. a theme toggle. `react-fast-compare` did **not** prevent the loop (it tracks the changing function identity).
- **Solution** (`dccbfbc`, `e0836e5`): **Memoise every hook input** — `const cloudWords = useMemo(() => words.map(...), [words])` and `useCallback` the `fontSize`/`rotate` accessors (typed `(word: Word) => …` from the lib's exported `Word`) — so the layout recomputes only on a genuine word/width change. Removed the dead `mulberry32` seed + `random` prop entirely and corrected the comment/spec (placement is `Math.random`; stability comes from input memoisation, not a seed). The colour theme then swaps via CSS only, with no re-layout.
- **Prevention**: When a third-party hook takes config options, **verify it actually forwards them** (read its dist) before relying on one — a typed-but-ignored option compiles and lint-passes while doing nothing. For any hook that re-runs an expensive effect keyed on input identity, **stabilise the inputs** (`useMemo`/`useCallback`) — an inline accessor/array/function can both reshuffle output and, if the effect `setState`s, spin an infinite loop that `react-fast-compare`-style guards won't catch. This class of bug is invisible to jsdom unit tests (the hook is mocked because there's no canvas) — it only surfaced in the **QC harness** (real browser); screenshot + check console errors at both viewports for any canvas/layout component. See memory `word-cloud-improvements`.

### 2026-07-19 - PATCH /history: autoflush fired the 409-guarded unique index during the pre-check → 500 (PR #147 whole-branch review)
- **Issue**: The history format-edit handler applied scalar edits (`row.date_completed = ...`) BEFORE its collision pre-check, then relied on a `try: flush() except IntegrityError → 409`. In the exact scenario the pre-check exists for, the endpoint 500'd instead — including the "date-only edit collision" the branch was advertised to fix, and even some *valid* combined date+format edits.
- **Root Cause**: SQLAlchemy **autoflush**: any `session.query(...)` after an ORM mutation flushes pending changes first. The pre-check query itself emitted the row UPDATE while `edition_id`/`date_completed` were in an intermediate state, so `uq_reading_history_user_edition_date` raised **outside** the guarded flush. `session.no_autoflush` would NOT have fixed the combined-edit sibling: `get_or_create` runs its own **explicit** internal flush.
- **Solution** (`0d01856`): Reorder — resolve `final_date` + `target_edition`, run the dup pre-check on those as plain parameters, and capture every lazy-load (`target_edition.narrators`) with the row still unmutated; apply mutations last, immediately before the guarded `flush()`, which is then the single UPDATE emission point (so the millisecond race genuinely maps to 409). Regression tests: `test_patch_date_collision_is_409_not_500`, `test_patch_combined_date_and_format_valid_at_final_state_succeeds`.
- **Prevention**: In mutate-then-check handlers, do ALL reads/pre-checks on computed final values BEFORE any ORM mutation — reorder, don't suppress autoflush. Every per-task review missed this; the **whole-branch adversarial pass** (CLAUDE.md #8) caught it: keep budgeting that pass. db_integration tests execute first in CI, which is where the regression tests bite.

### 2026-07-19 - CI-only 50/50 flake: same-date test seed + title-only row selection = random-UUID tie-break coin flip (PR #147)
- **Issue**: `test_patch_format_collision_is_409_and_rolls_back` failed `assert 200 == 409` on some CI runs and passed on others — same commit, split across push/pull_request triggers, twice.
- **Root Cause**: The test seeds a second "Shared Book" read at the fixture read's **exact `date_completed`**. `/history` orders by `date_completed DESC, ReadingHistory.id` — and `id` is a **random UUID** — so the helper `_my_entry` (title-only `next(...)`) picked the just-seeded audiobook row ~half the time, turning the PATCH into a same-format no-op 200. Locally invisible: db_integration tests don't run without Postgres.
- **Solution** (`bdc393a`): `_my_entry(client, fmt="ebook")` selects by title AND format; docstring records the hazard.
- **Prevention**: When a test seeds a sibling row at the SAME sort key as fixture data, any "first match" row pick becomes nondeterministic under a UUID tie-break — select rows by a distinguishing column, not list position. A pass/fail split across CI triggers on one commit is the flake signature: suspect ordering, not the product code first.

### 2026-07-19 - Frontend CI-only TS1294: `erasableSyntaxOnly` rejects constructor parameter properties; local `tsc --noEmit` doesn't see it (PR #147)
- **Issue**: `ApiError` used TS constructor parameter properties (`constructor(public status: number, ...)`). Local vitest + `tsc --noEmit` were clean; CI's `npm run build` (`tsc -b`) failed with TS1294.
- **Root Cause**: `erasableSyntaxOnly` (bans TS syntax with runtime semantics) is enabled only in the build's project config, which `tsc -b` honours; a bare `tsc --noEmit` resolved a different config and never applied the flag.
- **Solution** (`f864adb`): Explicit field declarations + assignments in the constructor; comment in `client.ts` records why.
- **Prevention**: Frontend "typecheck clean" claims must run the build's own command (`npm run build` / `tsc -b`), not a bare `tsc --noEmit` — they can check different configs.

### 2026-12-09 - Frontend views hung on "Loading…" forever on any failed fetch; Settings could overwrite saved libraries (GH #104, PR #159)
- **Issue**: Every view's initial load was `void getX().then(setData)` with no `.catch`: a rejected or non-OK fetch left History/Picks/Analysis on "Loading…" for good, the auth gate parked a failed access probe on "Loading…" with no retry, and Settings silently kept `saved = []` — so adding one library and hitting Save `PUT` the whole list and dropped the rest.
- **Root Cause**: No shared load/error/retry pattern, so each view re-implemented the happy path only. Errors were also untyped (`path → status` strings), so nothing could tell a 4xx from a cold-start 5xx.
- **Solution**: `frontend/src/lib/useLoad.ts` (loading / data / failed, one automatic retry on network or 5xx, manual `retry()`, `update()` that is a no-op until a load succeeded, stale results dropped) + `frontend/src/components/LoadError.tsx` + `frontend/src/lib/retry.ts`. `getJson` and the non-import mutations throw `ApiError` with the status. The auth gate retries twice, then shows `components/AccessRetry.tsx` (shared with the request-access status check). Settings gates Save and search on a successful load.
- **Prevention**: A new view that fetches on mount uses `useLoad(fetcher)` and renders `<LoadError what="…" onRetry={retry} />` for `failed` — never a bare `.then(setData)`. The fetcher must be referentially stable (module-level function), or it refetches every render. A view that saves a whole collection must gate the save on `data !== null`. In tests the automatic retry means a load only fails after **two** rejections (`mockRejectedValueOnce` twice); the backoff is zeroed in `src/test/setup.ts`. Test gotcha found here: `beforeEach(() => mock.mockResolvedValue(x))` with an expression body RETURNS the mock, and vitest runs a function returned from `beforeEach` as teardown — one phantom call per test that breaks exact call-count assertions; use a block body.

### 2026-12-10 - Deleting a Work entity-loads its suggestions (works-merge on a pre-migration schema)
- **Issue**: `apply_works_merge` runs `session.delete(work)`. SQLAlchemy loads `Work.suggestions`
  to detach the children — a full `Suggestions` SELECT naming the five columns migration
  `e5f6a7b8c9d0` adds. On a database that has not had that migration: `UndefinedColumn`, and
  the apply's transaction is gone.
- **Root Cause**: CLAUDE.md rule 11. The merge tool's own queries were made column-explicit,
  but a relationship load triggered by a delete is not a query anyone wrote.
- **Solution**: `set_committed_value(work, "suggestions", [])` before the delete (the plan
  already repointed or dropped every loser suggestion; a new one fails the foreign key, loudly).
  Every `Suggestions` load in `etl/dedup_backfill.py` carries `load_only` of the pre-existing
  columns; `to_read` is touched through the Core table behind a table-existence check.
- **Prevention**: `test_works_merge_to_read.py` runs plan and apply on the test database
  DOWNGRADED to the pre-state revision — the real pre-state, not a hand-dropped table. That
  fixture found this; reading the code had not. When a branch alters a model, grep the gate
  tools for `session.delete(` on any model with a relationship to it.

### 2026-12-10 - "localhost" makes every local db_integration connection take ~2s on Windows
- **Issue**: the whole integration suite took 40+ minutes against a local Postgres container
  with `POSTGRES_HOST=localhost`; with `127.0.0.1` it takes about 7.
- **Root Cause**: the container publishes on `127.0.0.1` only. `localhost` resolves to `::1`
  first; each new connection waits for that to time out. The suites create many engines.
- **Solution**: `POSTGRES_HOST=127.0.0.1` for local runs.
- **Prevention**: recorded in key_facts.md under Local Development.

### 2026-12-14 - Approved style tags with no embedding: hand accepts and a migration's inserts (#72 follow-up)
- **Issue**: on prod after #218, 7 approved `style_vocabulary` rows had `embedding IS NULL`:
  Cozy, Gothic and Whimsical (accepted with `scripts/style_vocabulary.py decide ... accept`) and
  the four `performance_type` tags migration `d0e1f2a3b4c5` inserted. One unembedded approved
  book tag makes `reads.book_tag_embeddings_complete` false, so free-text style requests go
  unmapped. The owner backfilled them with `embed_style_vocabulary.py --apply`.
- **Root Cause**: embedding was the caller's optional extra. The `decide` command passed no
  embedder (`main(embed=None)`), so `owner_decide` skipped it; a migration cannot embed; the
  discriminator swallowed a failed embedding silently. Nothing checked "approved implies
  embedded" afterwards.
- **Solution**: every accept embeds the tag from its stored row after commit
  (`tag_embeddings.fill_missing`), warning (never raising) on failure; each discriminator run
  first embeds any approved tag still without one and reports the count; a re-approval that
  changes the definition clears the stale vector. ADR-085 amendment.
- **Prevention**: runbook `style-rescout.md` §9 "Every approved tag gets an embedding": run the
  embed command after any migration that inserts or approves tags, and NULL the embedding in a
  migration that rewrites a definition. db_integration tests drive the owner CLI and the run
  through both a working and a failing embedder.

### 2026-12-14 - Two works carried another book's ISBN, year and co-author (wrong-record pollution)
- **Issue**: "God Storm" (Solitaire Townsend) and "The Goblin Horde" (Ivan Kal) had no tropes.
  Re-queued deep passes failed fast and gave up after 8 retries.
- **Root Cause**: added before the second-source ISBN check (#216) and the author-credit repair
  (#217). Each work's only edition had another book's ISBN, and that book's author was linked
  as a co-author: Max Lucado's *A Gentle Thunder* (with year 1995), and *Goblins and
  Gunslingers* (Ivan K. Conway). With no description and a mixed identity, the trope scout
  found nothing.
- **Solution**: the #217 tool's `--remove-links` (plan `dae01c53…`, applied by hash; both
  strays had no other work and were retired); guarded one-row updates cleared both ISBNs and
  the wrong year; "God Storm" renamed "Godstorm" (owner); deep passes re-queued. Both now have
  tropes.
- **Prevention**: new adds go through #216's ISBN cross-check. Older works may carry the same
  pollution with no symptom: catalog-wide audit parked as #230. A work whose re-queued deep
  pass stays empty is a metadata problem; read its record before re-queuing again (each
  re-queue costs up to 9 paid passes).

### 2026-12-14 - Gemini 2.5 Flash returns 404 for a key from a new project
- **Issue**: a Gemini key created in agentic-librarian-prod listed models but answered
  `generateContent` on `gemini-2.5-flash` with 404 "no longer available to new users".
- **Root Cause**: Google withdrew 2.5 Flash and 2.5 Flash-Lite from projects that had not
  used them. The old `agenticlibrarian` project keeps access only because it already used them.
- **Solution**: the secret was put back to the old key as a new version (copied inside Secret
  Manager, never printed), and the new version disabled, about 40 s after the change. Logs
  showed no instance started and no 404 in that window.
- **Prevention**: before swapping a model key, test a `generateContent` on the exact model
  the app uses, not just a model listing. The real fix is #193 (move off 2.5 Flash). Cloud
  Run resolves a `:latest` secret when an instance starts, so a bad latest version can reach
  new instances and jobs before any redeploy.

### 2026-12-17 - The eval judge's Claude CLI kept every prompt as a session transcript (#193, PR #290)
- **Issue**: each judge call left a `<session>.jsonl` under `~/.claude/projects/<cwd slug>/`
  holding the whole prompt (conversation, reader profile) and the answer: a third store for
  real readers' data, beside the run database and the local MLflow store. Found by both
  pre-compute reviews before any real reader's case was judged; one synthetic transcript from
  a live test existed and was deleted.
- **Root Cause**: `claude_agent_sdk` drives the bundled `claude` CLI, and the CLI saves a
  session by default. Nothing in the SDK's options says so; no test could see a file written
  outside the repo.
- **Solution**: the judge client passes `extra_args={"no-session-persistence": None}`
  (013dddc). Unit tests prove only that the flag reaches the command line. The operator-run
  live test (`test_evals_judging_live.py`) proves the effect: it lists the `*.jsonl` names in
  every project folder before and after one real call. It passed on the installed CLI on
  2026-12-17, and the smoke judge pass that followed left the count unchanged (271 files
  before and after 7 calls).
- **Prevention**: re-run the live test after any upgrade of the `claude` CLI or the SDK; the
  CLI's help says the flag "only works with --print", so the SDK's streaming mode honouring it
  is an observed fact, not a documented one. When a tool wraps a CLI, list what the CLI writes
  to disk on its own before sending it anyone's data.

### 2026-12-17 - A rubric's digest depended on the checkout's line endings (#193, PR #290)
- **Issue**: a judge verdict is counted only when its stored rubric sha matches the rubric
  file's. The sha hashed the file's raw bytes, and this Windows worktree held the rubric file
  with CRLF where the repository holds LF. Verdicts stamped here would have gone uncounted
  from any LF checkout (CI, WSL), and the other way round. Found by the adversarial pass
  before any verdict was stored.
- **Root Cause**: `core.autocrlf` gives a Windows working copy CRLF; a digest of raw bytes
  then names the checkout, not the content.
- **Solution**: `config.crlf_to_lf` reads CRLF as LF before hashing (013dddc). The rubric and
  persona digests use it, each with a test that the two forms of a file agree.
- **Prevention**: any digest of a checked-in text file that is compared across machines goes
  through `config.text_sha256` (or `crlf_to_lf`), never `sha256(read_bytes())`.

### 2026-12-17 - `writes_expected` raised KeyError on a case that names earlier picks (#193, PR #290)
- **Issue**: the first paid baseline recorded 3 scorer errors (`KeyError:
  'saved_picks_of_step'`) on `heavy-parenthetical-instruction-after-picks`, the only case that
  sets that field.
- **Root Cause**: `writes_expected` treated every set field of `WriteExpect` as a row count
  to look up. `saved_picks_of_step` is not a count; the `earlier_picks` scorer judges it. The
  field was added for one scorer and the other was not told to skip it, and no unit test ran
  `writes_expected` on a case that set it.
- **Solution**: a named `_JUDGED_ELSEWHERE` set that `writes_expected` leaves out (c3f475b),
  and a guard test over every `WriteExpect` field: each must be a count or be in that set.
  The baseline's 3 errors stay as recorded (scores are logged at run time); a comparison
  leaves errored results out of the pairing, so that case drops out of `writes_expected` on
  both sides.
- **Prevention**: a field added to a shared expectation model needs a decision in every
  scorer that reads the model; the guard test now fails until that decision is written down.

### 2026-12-29 - Three readers of a trope did not honour a removal (#377)
- **Issue**: found while checking what removing a trope does everywhere it is read, before the clean-up tool.
  (1) `ideas/search.check_books` took every justified link's trope name, of any status, into the check against the
  reader's refusals: a removed trope could still get a found book refused as "to_avoid". (2) `trope_backfill.plan_fallback_prune`
  deleted links of tropes named like the work's genre or mood whatever their status: a removed genre word would lose those
  links, and its re-approval would bring fewer back. (3) The trope discriminator's genre screens approve a proposal named
  like a catalog genre; once "Romance" is removed there is no approved spelling to alias "romance" to, so the word would
  come back approved under another spelling.
- **Root Cause**: each reader predates the removal (ADR-088) or never had to tell an owner's removal from a fallback.
- **Solution**: approved links only in `check_books`; the prune skips tropes rejected with no alias
  (`removed_trope_ids`); a spelling of an owner-removed trope is rejected by a structural screen (`REMOVED`) before the
  genre screens, and an empty spelling key never matches (ADR-135).
- **Second lesson (review of #390)**: the first prune mend reused `cleanup_held_trope_ids`, which also holds every
  trope in the decisions log; that set protects trope ROWS from deletion (the log's foreign key), not links, so approved
  genre tropes the discriminator accepted would never have been pruned again. Reuse a "held" set only for the reason
  it was made.
- **Prevention**: a status change is only as good as its readers. Before a tool changes a status in bulk, list every
  query on the table and its links and say what each does with the new status.

### 2026-12-31 - Two timing tests failed by chance on a slow runner; the volume match's inside-a-longer-name check was quadratic (#449)
- **Issue**: one CI job (run 52898432976) failed two tests that pass almost always.
  (1) `test_many_turns_waiting_on_a_hung_first_load_share_one_load_and_one_thread` got `[0]` for `assert peak == [1]`.
  (2) `test_a_pathological_message_is_cheap_to_read[text0]` took 2.5 s against a 2 s wall-clock bound.
- **Root Cause (1)**: not the one the issue named. The test counted `threading.active_count() - threads_before` after a
  fixed 0.1 s sleep, but the loader cannot still be unstarted then (the turns run before the sleep's timer, and
  `Thread.start()` returns only once the thread runs). So `[0]` means some OTHER thread counted in `threads_before`
  ended in the window, most likely a daemon loader of an earlier test in the file (deduced, not reproduced). A
  process-wide count measures every thread, not the cache's.
- **Root Cause (2)**: a wall-clock bound measures the runner as much as the work (`text0` costs 0.03-0.12 s here). And
  measuring it found a real cost: `names_volume` checked every find against every span of a longer series name
  (`any(...)` over `inside`), O(finds x spans). `"book 7 of cradle cradle " * 2000` cost 0.36-0.66 s and about 4x per
  doubling. Real-world size: the live caller (`mcp/server.py` `_names_pick`, via `_reader_texts`) passes only the
  reader's own messages (this turn's and the user rows among the newest 30 stored), each capped at 4,000 characters
  by the chat endpoint and matched one at a time. At 4,000 characters the quadratic part is about 1 ms a message
  (4.4 ms old, 3.2 ms new), so the fix is for the property, not for an outage.
- **Solution (1)**: the loader sets a `started` event; the test polls it on the loop (no helper thread, which would be
  one more thread) with a 30 s bound that only stops a broken test, then counts only NEW threads named
  `<logger>-refresh`, once at that moment and once after all twenty turns gave up waiting while the load still holds
  on `release`: `counts == [1, 1]`, plus `calls == 1`. Mutation check: with the in-flight sharing in
  `LoadedCache.start_refresh` disabled, it fails with `[20, 20]` (`calls` stays 1 there: the other loaders queue on
  the cache lock, so the thread count is the assertion that guards the sharing).
- **Solution (2)**: `_within_one(spans)` sorts the spans by start and keeps a running maximum of their ends. A find
  lies within one span exactly when the furthest end among spans starting at or before it reaches its end: one
  `bisect` per find. The spans are NOT merged: a find across two touching or overlapping spans lies within neither,
  and merging would change that answer. Equivalence: a test compares it with the old `any()` on 24,000 seeded random
  (spans, find) pairs; a scratch run compared the whole function against origin/main's on 911 messages (the eleven
  pathological ones and 900 generated, 271 true) with none differing. The test now holds the match to its growth:
  per input, least-of-three thread CPU time at 1x and 4x the size, `4x < 8 * 1x + 0.25 s` (linear is about 4x, square
  16x; 4x and not 2x because at 15-50 ms the Windows clock step of ~16 ms is a large part of a doubling), plus a 30 s
  wall backstop only for a hung test. Mutation check: with the old `any()` back, the quadratic input fails
  (0.203 s at 1x, 3.078 s at 4x) and the others pass. A twelfth shape from review, `"i gave cradle 7 "` repeated (every
  find refused by what precedes it), catches a look-behind searched from 0: 1.6 s at 1x, 25.9 s at 4x. The bound lets
  through a square-time part under about 40-47 ms at 1x (under about 0.5 ms a message at the 4,000 cap), and growth by
  n^1.5 is not caught. `_within_one`'s running maximum starts at -inf (review: -1 gave a wrong True for spans ending
  below -1, which `re` never yields); the equivalence test now draws negative spans.
- **Prevention**: count what the test is about (the cache's own threads by name and identity) and wait on a signal the
  code gives, never a fixed sleep. Bound the growth of a cost, not its wall time; and when a wall bound fails, measure
  before loosening it, since the bound may be all that stands between a quadratic term and the event loop.

### 2026-12-31 - The Claude route read the Gemini agents' model settings (#190, caught before it shipped)
- **Issue**: found while planning Claude in the web chat. The Claude backend took each agent's model from
  `LIBRARIAN_MODEL`, `ANALYST_MODEL` and `CRITIC_MODEL` (`core.claude_models.resolve`). Production sets
  `LIBRARIAN_MODEL=gemini-3.5-flash-lite`, which the route refuses by name, so every web turn opened on Claude the way
  the eval opens it would have failed.
- **Root Cause**: the route was built for the eval, whose configuration sets those settings to Claude ids; in the web
  process the same names hold Gemini ids.
- **Solution**: the web's route carries its own models (`Route.models`, from the preset `CLAUDE_WEB_PRESET` names), the backend runs them,
  and `claude_models.serving_models` gives them to the helpers behind `find_books` for the turn (ADR-144). Pinned with
  production's settings set: `test_api_chat_claude_route.py`.
- **Prevention**: before a path built for the eval is reached from production, read every setting it reads against
  `deploy.yml`'s values.

### 2026-12-31 - The Claude Librarian was told a different Explorer than Gemini's (#190, found by the conformance suite)
- **Issue**: the conformance suite's item 1, run on Claude for the first time (slice 7, S2), found the Claude Explorer
  function tool declaring its own docstring ("Discovers new and recent books on the web for what the reader is looking
  for...") where the registry, and ADK's Explorer agent tool on Gemini, say "Discovers new/recent books from the web
  using grounded search."
- **Root Cause**: the function tool took its description from its docstring; nothing compared it with the registry
  (the residual ADR-139 named: "rule 2's single source does not cover it yet").
- **Solution**: `claude_explorer.make_explorer_tool` sets the function's docstring to the registry's description
  (ADR-145). The suite now runs on both backends.
- **Prevention**: a second provider is not done until the conformance suite runs on it.
