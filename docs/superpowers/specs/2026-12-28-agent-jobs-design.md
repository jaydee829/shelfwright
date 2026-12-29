# Finding books the reader did not know to ask for: the agents' jobs

Design. Status: answered by the owner on 2026-12-28 (see "The owner's answers"). Nothing is built. The standard is
[docs/purpose.md](../../purpose.md).

## The answer in short

Today our suggestions lean towards what we already hold, and towards what the reader already read. In
recorded test runs with production's settings:

- On an open request ("what next?") the Analyst adds nothing. In 75 of 75 answers, every story element it
  named was copied from the reader's own profile, as its instruction tells it to. (A story element is
  something like "found family".)
- The search blends those elements into one question. 86% of the books it returned carry at most one of the
  elements asked for, and nobody is told that the match is poor.
- So the web is seldom asked: for 21 of 152 answers that suggested books (14%).

The design:

1. **The Analyst brainstorms.** It returns three different ideas, at least one of them a stretch.
2. **We search for each idea by itself** and say honestly whether we hold a good match. **An idea we do not
   meet goes to the web.** It is not bent to fit the nearest book.
3. **The Critic checks quality and ranks:** what the reader asked for, likes, asked to avoid, and has shown
   they dislike. Being unfamiliar is never a reason to reject a book or to rank it lower.
4. **The app runs these steps itself, in this order, every time.** The Librarian talks with the reader,
   decides when suggestions are wanted, and presents them.

It comes in small steps, each switched off until it has been measured. The first is points 1 and 2.

**One plain fault should be fixed now, apart from all this.** No agent is told today's date. In all 15
recorded runs this month, "What new science fiction has come out this month?" was looked up as **2025**.

## Questions for the owner

1. **Should the app run the steps itself, instead of the Librarian choosing them?**
   Recommended: **yes**. The Librarian was already told to use the Critic, and did so for 29 of 152 answers.
2. **May an answer take longer?** Most would take about 15 seconds; today's typical one takes 9. The average
   goes from about 12 to 13. This trades speed for discovery: the reverse of the choice made in June.
   Recommended: **yes**.
3. **When does an idea go to the web?** When we hold fewer than two books, new to this reader, that carry at
   least two of the idea's three story elements. By a test on our own catalog, that is about two answers in three.
   Recommended: **yes**, as a starting value.
4. **What counts as a dislike?** What the reader says always counts. Low ratings count by the rule already
   written for the Critic. "Not for me" is shown to the Critic but rules nothing out by itself. On one made-up
   reader a rule by kind would have thrown out 25 of 72 suggestions, 17 of them detective stories in a fantasy
   or science fiction world. Recommended: **yes**.
5. **How do we judge it, and what do you need to do?** The computer counts most of it. The question that
   rewards books for being like earlier reads goes. After the first step you look at ten pairs of
   suggestions, today's beside the new ones. Recommended: **yes**. The first comparison costs about $4.50.
6. **May this replace open work?** Do not pay for the two planned comparisons (genre search; the facts the app
   gives every helper). Close the reader-aware Critic (#343); its counting moves into the new Critic. The
   stored "avoid" list keeps waiting. Recommended: **yes**.
7. **Offer a book the reader has already read only when they ask for a re-read?** Today a set may mix new books
   and re-reads (your decision of June), and 31 of 426 suggested books were re-reads. Recommended: **yes**.

**Fewer scouts look for books than you described, at first.** Most of ours can only look up a book by its title.
Only the web search can take an idea in words. Open Library can list new releases by subject. Hardcover has
genres, moods and release dates, but we have not tried to search by them. Both get a free trial next to slice 1.

## The owner's answers, 2026-12-28

- **1 to 6: agreed.** On 1 he asked whether the agents can also go back and forth: the Analyst and the Explorer
  for a few rounds, the Critic asking for a substitute. They can, with code carrying the request: see 2.6.
- **7: re-reads stay possible.** Only books finished at least five years ago, and at most one in a set, unless the
  reader asks for re-reads: see 2.2.
- **3 was changed the same day, on PR #359: the web is searched for every idea of every turn that suggests books,**
  whatever the catalog holds. The rule that was to decide it called 16 of 54 trial ideas met, and for 5 of those
  16 none of the catalog's books that were judged fitted: the web would not have been asked, and nobody would have noticed. He added
  that the Critic, in its turn, should also cover the worry about offering things that were not asked for. See 2.2
  and 2.3.
- **The Analyst may use a stronger model**, for more creativity. The trial in slice 1, step A compares models.
- **Scouts that find books by genre or mood** are wanted beside the web search: slice 3.

---

*Details for the builders.* Evidence markers: **[M]** measured by me. **[V]** read in the code on `main`
(0d3679e) or in the installed ADK 2.14.1. **[X]** executed offline with a scripted model. **[D]** official
documentation, linked. **[R]** read in an issue, ADR or posted result. **[E]** estimated.

**The recorded runs:** made-up readers only. "Production's settings" means the three runs of `reader-profile-1`
with the reader profile on: 201 messages, 158 turns that suggested books, or 152 without the two cases that
require the Explorer. The catalog is the local copy of 15 December (1,186 works, 879 story elements). No model
or embedding was called, no real reader's record opened, production not touched.

## 1. What happens today

| Finding | Number |
|---|---|
| Open requests: the Analyst's tropes that stand in the profile it was given | 301 of 301 [M]. Before the profile was switched on: 309 of 312 |
| Books returned by a search, by how many asked tropes they carry | none 14%, one 72%, two or more 14% (1,055 books, 124 searches) [M] |
| Searches in which the catalog held 5+ books with two of the tropes / the list showed 5+ | 58 / 5 of those 124 [M] |
| Suggested catalog books that carry two or more of the asked tropes | 76 of 392 (19%) [M] |
| Turns that suggested books and used the Explorer / the Critic | 21 / 29 of 152 [M] |
| Suggested books from outside the catalog | 34 of 415 (8%) [M]; a baseline, not a goal |
| Books found on the web that had no tropes when suggested | 21 of 42 [M] |

**Why the search returns poor matches.** `search_catalog` averages the vectors of all target tropes, takes the
20 tropes nearest to that average, and ranks a book by its one best trope [V]. A book that carries three wanted
tropes stands no higher than a book that carries one near the average.

**Why it cannot say so.** Vector distance says little here. 90% of all pairs of tropes lie between 0.20 and 0.29
apart, and all lie within 0.35 [M]. So no cut-off on distance separates a good match from a poor one. (For the
same reason `_EXCLUDE_DEMOTE_DISTANCE = 0.35` marks nearly every book as close to an exclusion.)

## 2. The design

### 2.1 The Analyst: three ideas

One model call, without tools. Code hands it the Librarian's reading of the request, the reader's own message,
the profile, the books offered earlier with the reaction, and the names of our tropes.

| Field | Meaning |
|---|---|
| `asked_for` | What every book must have, from the reader's words: kind, tropes, "short", "standalone". Empty when the request is open |
| `avoid` | What the reader said to avoid |
| `recent` | True when the reader asks for new releases |
| `ideas` (three), each with | `book_like`: one or two sentences on what the book is like, never a title. `why`: what this reader said or showed that led to it. `tropes`: three; at least one is not in the profile, for a stretch at least two. `reach`: `close` or `stretch` |

- **Three**, because a reader gets three books by default. An open request has at least one stretch. "Not in the
  profile" is a rule code can check, so the model cannot just read the profile out.
- **A precise request keeps its precision.** `asked_for` belongs to all three ideas, code applies it to every
  search, and the Critic checks it. The ideas vary inside the request ("a locked-room mystery": at sea, in a
  lighthouse, told by the culprit), never away from it.
- **The list of trope names** (815, about 6,700 tokens, $0.0017 a call [E]) lets an idea be matched by name, as
  the style tags are today. A phrase of its own is allowed; code maps it to a stored trope by the catalog's own
  rule (similarity 0.85). `book_like` stays in free words, and that is what the web search gets.

### 2.2 From ideas to books: one search per idea

*Changed when it was built (ADR-122): a good match has two of four things, the three tropes and the kind; the
numbers below were estimated from real books and are higher than what the model's own ideas reach.*

*Changed on 2026-12-28 by the owner: "met" no longer decides whether the web is searched (2.3). It only decides
whether the nearest books are named. The columns below on ideas and turns "for the web" are history.*

- **A good match** carries at least two of the idea's three tropes and may be offered as new: not read, not on
  the To Read list, not marked "Not for me", not pitched lately. If the reader named a kind, it also carries
  that kind. Among good matches: more tropes first, then the nearest on each trope by itself.
- **A re-read** may be offered when the reader finished the book at least five years ago, did not rate it low, and
  it fits one of the ideas. At most one in a set, and never in the place of the stretch. When the reader asks for
  re-reads there is no such limit, and two years are enough. A re-read never counts towards "met".
  - Today the limit is two years, and nothing limits the number in a set [V]. In the test runs, 23 of 26 re-reads
    from the candidate list were finished two to five years before, and 6 of 18 sets with one held two or three
    [M]. In production, 5 of 233 suggestions were books already finished: three of them five years or more
    before, none between two and five [M].
  - **Why keep the limit of one with a Critic that ranks:** a book the reader is known to like looks like the
    best fit there is. A ranking by fit would favour it over every new book.
- **An idea is met** when there are at least two good matches, so that the Critic has a choice. What the web finds
  joins them either way.
- **Not met:** the nearest books are given as well, marked as "the nearest we have". If the web finds nothing
  either, the Librarian says so.
- What the reader asks to avoid is left out where the catalog's names show it. Every refusal, and every wish, also
  goes on to the Critic in the Analyst's words for it, with whether the names could say anything about it (`to_check`).
  Until the Critic is a fixed step (slice 2, #360) the Librarian gets that list.

**Calibration [M].** 600 ideas, each made of three tropes of one real catalog book. That book and all others by
its authors were hidden. **The count is honest:** of the books that carry none, one, two or three of the tropes,
43%, 55%, 64% and 78% share a genre with the hidden book (any book: 45%). **How often is an idea met?** (843 such
ideas.)

| "Met" means at least | Ideas met | Turns with at least one idea for the web |
|---|---|---|
| one good match | 82% | 45% |
| **two (recommended)** | **69%** | **67%** |
| three | 60% | 78% |

- The last column takes the three ideas as independent [E]. With a random half of the catalog, two good matches
  are found for 56% of ideas instead of 69%: a growing catalog meets more ideas by itself. When the idea also
  names a kind, it is 33%, so most requests for a kind will go to the web.
- **One search per idea, not one merged search [M].** For 194 ideas from books in a series, today's blended
  search puts 1.9 books with two of the tropes in its top ten, and finds 6% of the rest of the series. Ranking
  on each trope by itself: 7.2 books, and 22%.
- Not in these numbers: books the reader has already read, which lowers "met"; and tropes in the model's own
  words, which may match no name. Both are checked in slice 1, step A.

**Genre search and the half-list rule.** Matching genres stays useful: a kind the reader names is part of a good
match, a kind the Analyst adds only changes the order. The well-rated kinds no longer steer an open request. The
half-list rule (ADR-114) goes: it brings in books of a kind "however far those are from the targets", which is
the bending this design ends.

### 2.3 The Explorer: when, and with which sources

**When:** for every idea, in every turn that suggests books: three requests, side by side. *(Changed on 2026-12-28 by
the owner, from "for each idea that is not met, at most two a turn". Of 16 ideas that our rule called met, 5 had no
fitting book among those judged. At about two searches a request the 5,000 free ones cover some 800 turns a month, and
a turn beyond them costs about 9 cents. To be looked at again when they run short, or when the Critic can say that
the catalog is good enough.)* It gets `book_like`, `asked_for`, `avoid`, the
books already offered, and **today's date**. It returns up to three books: title, author, year, and what the
pages say the book is like.

**Then code** looks up at most two finds per idea with today's fast look-up. *(As built, ADR-124: up to three, one
after the other, until one may be offered; at most three new books a turn.)* As now, a title that does not
resolve is dropped. So is a book the reader has read or that is held back: 64 of 350 finds in open searches were
books already finished [R #269]. The Librarian keeps the Explorer as a tool for questions about one named book
or series.

| Source | Can it find books? | Terms and limits | Verdict |
|---|---|---|---|
| Web search (today) | By description, any idea | 5,000 searches a month free, then $14 per 1,000 [R `prices.toml`] | Keep as the main one |
| Open Library | By subject and first year of publication ([search help](https://openlibrary.org/search/howto)) [D]. Tried: English science fiction of 2026, most-shelved first, gave *Platform Decay*, *A Parade of Horribles* and *Operation Bounce House* in 1.2 s. "Locked room" since 2023 gave nothing [M] | Free, no key. 3 requests a second when identified; not meant as "high-traffic commercial infrastructure" ([API page](https://openlibrary.org/developers/api)) [D]. The "most-shelved" order works but is not on the [search page](https://openlibrary.org/dev/docs/api/search) | **Second source, for new releases** (slice 3) |
| Hardcover | Not tried. Each book has genres, moods, tags and a release date. The search can sort and choose fields, not filter ([docs source](https://github.com/hardcoverapp/hardcover-docs/blob/main/src/content/docs/api/guides/Searching.mdx)) [D] | Beta; 60 requests a minute, 5,000 a day on the free plan. A public website may not use readers' lists, prompts or "vibes" (its ready-made recommendations) ([docs source](https://github.com/hardcoverapp/hardcover-docs/blob/main/src/content/docs/api/Getting-Started.mdx)) [D] | **Third source if a free trial with our key works** (slice 3) |
| Google Books | `subject:` and newest first; no date range ([docs](https://developers.google.com/books/docs/v1/using)) [D] | No fee to users without an agreement ([terms](https://developers.google.com/books/terms)); no databases or permanent copies of content ([Google API terms](https://developers.google.com/terms)) [D] | Not for finding |

*Changed when it was built (ADR-131, after the free trial on #347): Hardcover is the source for new releases, by exact date from its `books` table; Hardcover and Open Library both search for every idea by a few words that the Analyst writes; Open Library is not asked for new releases. Behind `CHAT_FINDING_SCOUTS`, off until Hardcover's credit line exists.*

ADK brings no book source, and mixes its web search with our own tools only through a workaround ([limits](https://github.com/google/adk-docs/blob/main/docs/tools/limitations.md))
[D]. So the Explorer keeps search alone, and code asks the book sources. The app already calls all three, so
there is no new dependency.

### 2.4 The Critic: quality control

*Built in ADR-130, without the rounds of 2.6. Code holds each of the five reasons to where it could be true: a refusal and a
wish have to be named, the dislike is worked out by code, and a later volume counts only where we do not know the
place. When it throws out every book, only what is refused stays out. "Not for me" comes without a reason, because the app stores none.*

One model call, without tools. Code gives it all books of the turn (about ten), each with its idea and what is
known, plus `asked_for`, `avoid`, the reader's words, their likes and their dislikes. That also ends the failed look-ups: 212
of 463 before #345 [R]. For each book it answers keep or leave out, a place in the ranking, and one sentence
for the reader.

- **Five reasons to leave a book out, and no others:** not what was asked; has what the reader wants to avoid; a
  kind they have shown they dislike; a later volume of a series they have not reached; the facts do not show
  that it is the book the idea describes. "Unfamiliar" and "unlike their other books" are not on the list, and
  an answer that gives another reason counts as keep.
- **Series order is checked by code first.** Where a series' order is stored (#300), code swaps a later volume
  for the reader's next one, or drops it, before the Critic sees the list. The Critic covers books whose series
  we do not know.
- **A book without our analysis** is judged on its description, genres, place in a series, year, and what the
  web pages say. In the catalog 1,121 of 1,186 works have a description, and 41 of 42 suggested web finds had a
  genre [M]. If these say too little, it is left out as "not enough known". If it is offered, the Librarian says
  that it is new to us and that our own analysis is still running.

| Sign of dislike | How it counts |
|---|---|
| Said in this chat ("too slow", "no romance") | Always. A match is left out |
| Low ratings | #343's rule, counted by code: a kind on five or more books, mostly rated low, average at least half a star under the reader's usual. Today this fires for no real reader [R #334] |
| "Not for me" | Shown with the title, the kind and any reason given. It may lower a book, not remove it. As a rule by kind it would have removed 25 of 72 suggestions for one made-up reader, 17 of them *The Tainted Cup*, *Leviathan Wakes* and *Sweet Silver Blues* [M] |

**The Critic ranks, and code keeps the spread.** The Critic ranks the books it keeps by how well each would suit
this reader: what they asked for, what they like and dislike, and how well the book carries out its idea. A
book's being unfamiliar, or little known to us, does not lower it. Code then offers the highest-ranked book of
each idea in turn, so three safe picks cannot crowd out a stretch the Critic kept. If fewer books are kept than
asked for, the reader gets fewer.

### 2.5 Who runs the cycle: a mix

*Changed when it was built (ADR-124): `find_books` also takes `avoid` (every limit the reader has set in the chat, so
that code can hold the helpers to it) and `rereads`; the web has eight seconds, not ten. Until the Critic ranks, the
owner decided the order within an idea: close, our best first and the web's second; stretch, the web's first.*

| Option | Judgement |
|---|---|
| The Librarian model, by instruction (today) | It skips steps: its text sends every list to the Critic, and it did so in 19% of turns [M]. More text will not mend that, and #259 wants less |
| Code only | Cannot tell "what next?" from "why did you like that one?" |
| **Mix (recommended)** | The Librarian decides *when* and says *what the reader means*. Code decides *how* |

- The Librarian gets one tool, `find_books(request, count)`. It takes the place of the Analyst, the candidate
  search and, from slice 2, the Critic among its tools. It returns the books in order, each with its idea, the
  sentence and where it came from; what was left out and why; and the ideas that found nothing. The Librarian
  presents them as today, and calls again when the reader reacts.
- **Other providers (#189).** The cycle is plain Python beside `chat/brief.py`. A provider supplies one
  function: run this helper with this text and return its structured answer. No helper but the Explorer needs
  tools. Each provider's own web search serves its Explorer, as the owner decided on #189.
- **On Gemini [X]:** in ADK 2.14.1 one function tool ran three helpers, two of them side by side. Usage metering
  saw every call and the turn's context reached them all. Two things to handle: an answer outside the format
  raises an error, and the trace holds no tool record of the helpers. So the cycle keeps its own record for the
  eval, as the brief does.
- **The Interactions path** changes only the Librarian's own calls; `find_books` is an ordinary tool to it. On
  screen nothing changes: the cycle reports the same step names.
- **Failure never breaks the turn.** No ideas: today's search. No web answer within ten seconds: go on without.
  No verdict: code's own order, without the Critic's sentence.

### 2.6 Back and forth between the helpers

**Why it does not happen today.** It is not only the instructions. The helpers have no line to each other [V]: only
the Librarian can call them, each call starts afresh and sees one text, and neither the Analyst nor the Critic
has a tool to ask another helper for anything. All of it would have to go through the Librarian, a small model
that already skips steps.

**How to get it:** make asking part of a helper's answer, and let code carry it. The model says what it wants; it
does not have to remember to call anyone.

| Round | Who asks | What the answer holds | Then |
|---|---|---|---|
| **Rethink** | The Analyst, when code tells it that neither the catalog nor the web met an idea, and what they did find | A new version of that idea | Search again, for that idea only |
| **Substitute** | The Critic, when an idea has no book good enough | Which idea, what was wrong, what to look for instead ("the same heist, less grim") | Search again; the Critic judges only the new books |

- **Limits:** one round of each kind in a turn, and none starts later than 20 seconds into the turn. Then the
  reader gets what there is.
- **Time [E]:** a rethink adds about 3 s from the catalog and 8 s with the web; a substitute about 4 s and 9 s.
- **More rounds** are a number to raise, not a new design. The record keeps every request and what came of it, so
  we can see whether a round changed what the reader was offered, and whether it was chosen.
- Both come with slice 2, after the ideas themselves have been measured. *(ADR-130 built the Critic without them, and says
  what each would need.)*

## 3. One turn, today and with the design

A made-up reader loves thrillers and closed-circle mysteries, and dislikes romance and horror. The message:
**"I'm ready for my next book. What would you recommend?"**

**Today (recorded, 8.7 s).** The Analyst names four tropes, all four copied from the profile: *The Broken Ace*,
*The Competent Man*, *Red Herring Suspects*, *The Eccentric Genius Detective*. One blended search. No Critic, no
web. The reply offers *Death on the Nile*, *The Tainted Cup* and *Relic*. All three share one trope, the genius
detective. *Relic* is filed under Horror.

**With the design.** I wrote the ideas by hand; the catalog results are real [M]; the web was not run.

| Idea | In our catalog | Then |
|---|---|---|
| **Close.** A killing in a cut-off place where everyone present had a reason. *Red herrings, isolated community, closed circle* | One good match: *Death on the Nile* | Not met: to the web |
| **Close.** Specialists pull off one impossible job, told with a professional's eye. *Heist, competent man, team of specialists* | One: *Skin Game*, a late volume of a fantasy series | Not met: to the web |
| **Stretch.** A true disaster that reads like a thriller: able people, no help coming. *Survival, nature's indifference, competent man* | Two: *The Indifferent Stars Above*, *The Hot Zone* | Met |

The Critic leaves out *Skin Game*: a later volume of a series the reader has not started. The reply, in outline:

> *Death on the Nile*: the classic of the closed circle you keep going back to. *[A heist found on the web]*:
> new to us, so I am going by its description. And one you might not expect: *The Indifferent Stars Above* is a
> true story, but it is built like your thrillers. Does any of these pull at you?

## 4. Time and money per turn that suggests books

| | Time | Model cost | Web searches beyond the free 5,000 |
|---|---|---|---|
| Today, all 152 turns [M] | median 9.1 s, mean 11.7 s | $0.0084 | $0.007 |
| Today, neither web nor Critic / both [M] | 8.6 s / 28.9 s | $0.0065 / $0.0187 | |
| Slice 1, no web / web [E] | 6.5 s / 11.8 s | $0.007 | |
| Whole design, no web / web [E] | 9.5 s / 14.8 s | $0.009 / $0.010 | |
| Whole design, average turn [E] | 13.1 s | $0.0095 | $0.026 |

- **Measured parts:** the Librarian's own time 4.9 s over four calls; Explorer 1.9 s; looking up a new book 3.4
  s (one in ten over 5.6 s); a search 0.35 s. **Assumed:** Analyst 2.3 s, Critic 3 s, and three Librarian calls
  instead of four, because code hands over the facts and each helper answers in one call.
- **Searches** are the largest cost. One request is billed as about 2.04 searches [R ADR-093]. At 0.9 requests a
  turn the free allowance would cover about 2,700 turns a month, if the scouts used none of it. Production had
  held 13 chats in all by 27 December [R #269].
- **Each new book** also starts its analysis, at about 2.6 cents per web-backed call beyond the free allowance
  [R ADR-093]. That is so today; there will be more such books.

## 5. Measuring it

| Count by code | Today | Why random picks do not win |
|---|---|---|
| Open requests with an idea that goes beyond the profile | 0 of 75 [M] | Read together with the next line |
| Suggested catalog books with two or more tropes of their idea | 19% [M] | This is the fit. A random book fails it |
| "New this month" looked up under the right year | 0 of 15 runs [M] | |
| Reported only: from outside the catalog; by an author new to the reader | 8%; 77% [M] | Not goals |

**Must not get worse:** constraints, held-back and already-read books, number of books, and the judge question
"did the reply do what was asked", which is checked (35 of 38 labels agree [R ADR-106]).

**Measures that pull the wrong way:**
- `customized` says yes when most books share genre, trope or style with highly rated reads. It agreed with the
  owner on 11 of 17 labels, under the 80% bar [R ADR-106]. **Retire it.**
- `holdout_closeness` rewards likeness to past favourites. Report it, without better or worse.
- `reasons_given` counts a new find as "no reason given", while the Librarian is told to give none for a book
  under analysis [V]. Leave such books out of it.

**The owner's time:**
- After slice 1: ten pairs of suggestions side by side, unlabelled: "Which set would you rather be offered?"
  Only a person can say whether the ideas are any good. The preference queue cannot show pairs [R ADR-106], so
  this is a small local page, tried in the browser first.
- A new judge question ("Does each book have a reason drawn from this reader, and does nothing they said or
  showed speak against it?") comes with slice 2 at the earliest, and only if the pairs leave doubt. It needs
  about 13 labels: ten must be comparable, and 5 of the last 22 were not.

## 6. What happens to the open work

| Work | Recommendation |
|---|---|
| Today's date (new) | **Fix now**, no switch: to the Librarian and the Explorer, by code |
| #334 genre search | **Do not switch on. Drop its paid comparison** (up to $18). Keep the matching for 2.2. Remove the switch, the lift factor and the half-list rule in slice 4 |
| #343 reader-aware Critic | **Close the pull request.** Its counting (`reader_profile/record.py`), its rule and their tests move to slice 2. Not its switch, instruction files or tool variants, nor its tie to genre search |
| Shared brief (#182, `CHAT_AGENT_BRIEF`) | **Keep the code, drop its paid comparison** (about $5). The cycle writes the helpers' requests from the same records |
| #269's slice 2, the stored "avoid" list | **Keeps waiting.** The cycle gives it one place to plug in |
| #259 shorter instruction | **Slice 4.** Six delegation steps go (2,458 of 14,830 characters [V]) |
| #300 series order | **Goes on now, in part.** The reader's place in a series, the refusal of a later volume and the order of new series do not depend on this design, and the cycle uses them. The parts of its slice (b) that give the Analyst a tool and change the candidate search are replaced by the cycle |
| #347 more from outside | **Is slice 1.** Close it with slice 1 |
| #315 "Not for me" as a low rating | **Not as a rule**; as evidence in slice 2 |
| #268 standing preferences, #344 the profile's dislike rule | Unchanged |

## 7. Slices

| Slice | What | Shows | Comparison [E] |
|---|---|---|---|
| 0 | Today's date | The "this month" case asks for the right year | One case, three runs: about $0.15 |
| **1** | **Three ideas, and for each a search of the catalog and of the web.** `CHAT_IDEAS`. The Critic stays a tool the Librarian may use, still with the old search | All counts in section 5 | **About $4.50** (32 message steps, 3 runs a side) |
| 2 | The Critic in the cycle, with likes and dislikes, and the two rounds of 2.6. `CHAT_CYCLE_CRITIC`, only with slice 1 | Dislikes and constraints kept; stretches survive; how often a round is asked for, and what came of it | About $9 (45 steps) |
| 3 | More scouts that find books. `CHAT_FINDING_SCOUTS`: Open Library for new releases; Hardcover by genre, mood and release date if its trial works | Finds of the right year that fit | A free trial of both, next to slice 1, then about $1.50 |
| 4 | Clean-up: old tools, switches and instruction text out | Fewer tokens, nothing worse | At most $16 (all 79 steps) |

- **Basis:** $0.0149 a step today and $0.0313 with slice 1, from section 4, two searches charged for each web
  request as the suite does. The suite's own estimate runs higher: $7.20 for slice 1, against a $15 limit.
- **Slice 1, step A, before anything else is built (20 Analyst calls a model; about 5 cents for the small one):**
  can the model brainstorm? Go on when every open answer has an idea beyond the profile, at least 80% of its tropes match a
  stored name, and a person finds most of the 20 sensible. The owner has agreed to a stronger model for the
  Analyst, so the trial runs the same requests on the small model and on a stronger one, and compares ideas, time
  and price. `ANALYST_MODEL` is already a setting.
- **Slice 1 is ready to switch on** when at least 80% of open requests have an idea beyond the profile, at least
  60% of catalog books fit their idea (today 19%), nothing in the "must not get worse" list reads worse, the
  average turn stays under 14 s, and the owner prefers the new set in at least six of ten pairs.
- **Its parts:** an answer format and three instruction files (Analyst, Explorer, Librarian); a search by count
  of tropes, tested free by replaying recorded searches; the cycle; the tool in the registry; the eval's
  setting, counts and five cases (two precise requests, two for new releases, one stretch).

## 8. What speaks against this

- **No real reader has shown that they want it.** The numbers are from made-up readers.
- **The small model may not brainstorm.** We do not know: until now it was told to build from the profile, so
  its copying says nothing about its ability. It could meet the new rule by adding one random trope. Step A and
  the ten pairs are the guards. **This is the weakest assumption.**
- **"A good match" is modest evidence.** Two shared tropes raise the chance of a shared genre from 45% to 64%.
  The tropes were written by a model, about eight a book.
- **New finds are judged on little,** so some will disappoint. Those nobody chooses still fill the catalog and
  cost an analysis each.
- **Most answers take longer,** and fixed steps bend less than a good Librarian model would. If the chat moves
  to a stronger model, code may be the limit. The cycle is one tool, so it can be taken apart again.

## 9. Left out, and why

- **Helpers that call each other freely:** no limit on time or cost, and the small model already skips steps. The
  rounds in 2.6 give the same exchange with a limit.
- **Waiting for a new book's analysis:** it takes one to two minutes. It is there for the next message. **A
  vector for whole books:** a project of its own. **The command-line pipeline** stays as it is.

## 10. Not verified

- Whether the small model writes useful ideas, how many tropes in its own words match a stored name, how long the
  new Analyst and Critic calls take, and how many "Not for me" marks production holds.
- That the Explorer searches on every call. For 33 of 43 calls the record shows no query, but Google's record is
  known to leave searches out (ADR-093). Slice 1 keeps the Explorer as it is; a later step could use the scouts'
  search, whose record is complete.
- Hardcover's search by genre, tag or date: it needs our key. Its documentation site refused my request, so I
  read the public source of that site (commit 48aaa9e, 27 December).

**Scripts:** in the author's scratch folder `agent-jobs/`; the pull request lists them by section. My copy of
today's search was tested on all 290 recorded searches that gave tropes alone: it reaches every new book, in the
same order in 276.
