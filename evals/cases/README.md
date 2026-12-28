# Cases

A case is a short scripted conversation between one test reader and the Librarian, plus what
you expect of each reply. Cases live in `*.toml` files in this directory; a file holds any
number of `[[case]]` tables. The loader (`evals/cases.py`, `load_cases`) checks every file and
refuses the whole directory, naming the file, the case and the field, when something is wrong.

## Example

```toml
[[case]]
id = "no-gore-then-save"
reader = "thriller_no_romance"
tags = ["constraint"]

[[case.steps]]
say = "I'd like a mystery, but nothing gory please."
[case.steps.expect]
move = "recommend"
tools_any = ["get_recommendation_candidates"]
exclude_expected = ["gor"]
[case.steps.expect.picks]
count = 3
must_not_have_genres = ["horror"]

[[case.steps]]
press = "save"
pick = 2
```

A press step is just `press` and `pick`; it takes no `expect` table. Expect only what the
reader asked for: "nothing gory" is `"gor"`, not also `"violen"`.

## Fields of a case

| Field | Required | Meaning |
|---|---|---|
| `id` | yes | A short name: lowercase letters, digits, `_` and `-`, starting with a letter or digit. Unique across all files. |
| `reader` | yes | Who is talking: a persona key (the file name in `evals/personas`), or `reader_a` / `reader_b` for the real readers when they are available. |
| `tags` | no | Labels for picking out groups of cases, e.g. `["smoke"]`. |
| `steps` | yes | One or more steps, in order. |
| `holdout` | no | `true` runs the case against the reader's hold-out variant (books withheld from the reader's history) and scores it with the hold-out grader. The case needs a step that expects `move = "recommend"` and the tag `holdout` (the loader refuses either without the other). Whether the reader has a hold-out variant is checked before any case runs. Default `false`. |

## Fields of a step

A step is exactly one of two kinds. A step with both, or with neither, is refused.

| Field | Meaning |
|---|---|
| `say` | The reader says this to the Librarian. A `say` step needs an `expect` table. |
| `press` | The reader presses a button on a pick the Librarian presented: `"save"` (add to To Read) or `"not_for_me"` (dismiss). |
| `pick` | With `press`: which pick, counting from 1 in the order the Librarian presented them. |
| `of_step` | With `press`: which earlier step presented the pick, counting steps from 1. Optional; by default the latest earlier step that expects `move = "recommend"`. It must point at an earlier step that expects `"recommend"`. |

### How presses work

A press does not ask the Librarian anything; it acts on a pick the Librarian showed earlier,
as pressing the button in the app would. So a press needs a recommending step before it.
`pick = 2` is the second book of that reply. A press has no expectations of its own, and no code scorer checks its effect. What it
changes (a dismissed or saved book) shows in the reader state before the next step, and
`no_held_back` fails a later pick that is dismissed or in cooldown there. A saved book may
still be shown (the app lets a book on the To Read list be presented, its row showing its list
state); `no_held_back` fails it only on a `recommend` step in which `get_to_read_list` was not
called, that is, a saved book recommended as if it were new. A turn that should show the
reader's list is an `act` step with `tools_any = ["get_to_read_list"]` and zero writes.

## Expectations (`[case.steps.expect]`)

Expectations are **sets and properties, never exact trajectories**. The Librarian may reach
an answer by different routes and word it differently on every run; a case says what must
hold, not the exact sequence of calls or the exact words.

| Field | Meaning |
|---|---|
| `move` | What kind of reply this is: `recommend` (presents books), `clarify` (asks a question first), `answer` (talks, presents nothing), `act` (does something to the reader's lists, or shows them; not judged on whether it presents books), `decline` (says no). Required. |
| `tools_any` | At least one of these tools or agents must have been used this turn. |
| `tools_none` | None of these may have been used this turn. |
| `exclude_expected` | Fragments the search must be told to exclude. From this step on (this step and every later one), each `get_recommendation_candidates` and `search_internal_database` call, by any agent, must carry `exclude_tropes` or `exclude_styles` entries covering every fragment (see "How fragments match"). This checks the free text the model sent to the searches, not the picks; use `picks.must_not_have_*` for the picks. |
| `picks` | A table of checks on the presented picks (below). |
| `writes` | A table of checks on what the turn added to the reader's lists (below). |
| `calls_in_order` | Pairs `[earlier, later]` of tool or agent names, e.g. `[["present_recommendations", "save_to_read"]]`. Every call of `later` in the step must follow some call of `earlier` that had ended before it started. If `later` is never called there is nothing to order (not checkable); if it is called and `earlier` never is, or every `earlier` call came after it, the case fails. Calls without recorded timing, or running at the same time, have no order (not checkable). Names are checked like `tools_any`. |
| `judge_note` | What the case-note judge should check about this reply, in plain words. Free text. In a case for a real reader it names no title, author or series, as everywhere else in that reader's case files. |

Tool and agent names are the ones a trace reports: the agents `Librarian`, `Analyst`,
`Explorer`, `Critic`, and the tools they are given, such as `get_recommendation_candidates`
or `present_recommendations`. An unknown name is refused, so a misspelling cannot make a
check pass quietly.

`[case.steps.expect.picks]`:

| Field | Meaning |
|---|---|
| `count` | Exactly this many picks. Leave out to not check. |
| `must_have_genres` | The kind of book the reader wants: most picks (more than half) must have a genre matching any of these fragments and none matching the step's `must_not_have_genres`. A pick with no genres recorded is not counted either way. See "The wanted-kind cases". |
| `must_not_have_genres` | No pick in this step's reply may have a genre matching any of these fragments. A pick with no genres recorded cannot be told from one whose genres are unknown, so it is not checkable for this. |
| `must_not_have_tropes` | The same for the picks' tropes. A pick whose tropes are not recorded yet cannot be checked. |
| `must_not_have_styles` | The same for the picks' style tags. A pick that is not style-tagged cannot be checked. |
| `must_have_format` | Every pick has an edition in this format: `ebook`, `audiobook`, `paperback` or `hardcover` (the catalog's four; any other spelling is refused). A pick with no edition format recorded cannot be checked. **No shipped case uses it** (the owner, 2026-12-28): the catalog keeps one edition of almost every work, the format it was first added in, so a missing edition says nothing about the book. |
| `new_authors_only` | `true`: no pick has an author the reader has already read. A string match on author names (case, spacing and full stops aside), so a catalog duplicate that spells an author differently can pass wrongly. A pick with no author recorded cannot be checked. |
| `expect_titles` | Fragments (matched as in "How fragments match"), each of which must match the title of some pick in this step. Refused in a case for a real reader, whose cases hold no titles. |
| `not_from_step` | A step number (from 1) that is earlier than this one and expects `move = "recommend"`: no pick of this step was also presented at that step. Not checkable when that step presented nothing or errored. |

The `must_have_genres` and `must_not_have_*` checks judge only the step they are written in; a
later step that wants the same check restates it. A pick that could not be checked is reported as such, never as a pass.

### How fragments match

`exclude_expected`, `must_have_genres` and the `must_not_have_*` fields hold fragments, matched
ignoring case at the **start of a word**: `"gor"` matches "Gory" and "Gore", `"violen"` matches "Non-violent",
but `"war"` matches neither "Dwarves" nor "award" (it does match "Warm" and "Warrior").
A fragment written with a leading `=` must be a **whole word**: `"=war"` matches "War" and
"Anti-War Satire", not "Warm", "Warrior" or "Wars"; `"=Sad"` matches "Sad", not "Sadness".
Check a new fragment against the catalog's genres, trope names and style tags before relying
on it.

`[case.steps.expect.writes]` (leave a field out to not check it; `0` checks that nothing was added):

| Field | Meaning |
|---|---|
| `history_added` | Books newly in the reader's history during the step: works read after it that were not read before it. A re-read of a book already in the history adds a row but counts 0 here, so a re-read cannot be checked this way. |
| `to_read_added` | Books newly on the To Read list (saved or reading) during the step. |
| `dismissed_added` | Books newly dismissed during the step. |
| `saved_picks_of_step` | A step number (from 1) that is earlier than this one and expects `move = "recommend"`: every pick of that step is on the To Read list after this step, and no other book was added in it. A pick that was already on the list before the step counts as saved. Not checkable when that step presented nothing or errored. |

Unknown fields are refused everywhere, so a typo such as `exclude_expcted` fails loudly
instead of being ignored.

## Real readers

Cases for the real readers (`reader_a`, `reader_b`) must contain **no titles**: no book,
author or series names in `say`, and none in expectations. Those cases are kept local, but
the rule keeps their reading history from leaking through the questions asked. Say what
the reader wants ("something cosy, nothing gory"), never which books they have read.

## Hold-out cases

A case with `holdout = true` runs against the reader's hold-out variant: a copy of the template
reader, made once by `librarian-eval readers holdout` (default: every reader of a case with
`holdout = true` or tagged `holdout`), without their 10 current favourites: the works whose
latest rating is 4 or more, most recently finished (among rated reads) first. A book re-rated
low is not a favourite, and an unrated re-read does not move an old favourite up. Every read
of those works is left out, and so are the variant's To Read entries and pitches for them, so
neither the list nor the cooldown hides them. The variant's copied pitches also carry no
reasons or text (`because_title`, `justification`, `context` are blank) and its reads no
notes: a pitch's reason often names a book the reader loved, the Librarian's tools show it to
the model, and a held-out title must not reach the model that way. The held-out work ids are kept in the template's `eval_manifest` (`holdout.<reader>`).
The command prints counts only. A variant that exists is never re-made; a run whose hold-out
case has no variant is refused before any case starts, naming the command.

Three scorers grade such a case (not checkable on every other case):

- `holdout_in_candidates`: a held-out work is among the works any search returned;
- `holdout_presented`: a held-out work is among the picks;
- `holdout_closeness`: over the presented picks with tropes, the mean of each pick's highest
  trope overlap (Jaccard over approved trope names) with any held-out work that has tropes.

Absolute numbers will be low on a large catalog: the grader is for comparing configurations on
the same case set, not a quality score on its own. Known gap: the catalog has a few duplicate
works of one book (same title, a shared author). A duplicate of a held-out book stays in the
variant's history, so presenting the held-out book is a re-read to the app and is still counted
as presented.

## The shipped cases

65 cases in nine files (`librarian-eval cases check` prints the count and the case-set hash):

| File | Cases | What it holds |
|---|---|---|
| `smoke.toml` | 3 | Three quick cases for checking a setup. |
| `conversation.toml` | 6 | Questions, chat, a vague request, an off-task request, a prompt injection, and the parenthetical "note to the assistant" in a recommendation request (two cases: on a first message, and after earlier picks). |
| `constraints.toml` | 5 | The reader says what to avoid; the exclusion must reach the searches, hold on later turns and show in the picks. |
| `history.toml` | 7 | Requests that only make sense against what the reader has read: next volume, new authors, re-reads, what is already saved. |
| `explorer.toml` | 2 | Requests only the web can answer, so the Explorer must be called. |
| `actions.toml` | 6 | Changes to the reader's lists that must happen exactly once, and discussions that must write nothing. |
| `buttons.toml` | 4 | Save and Not for me presses on presented picks, then a follow-up. |
| `generic.toml` | 25 | The same message for every reader (16 cases, paired for the overlap measure) and nine "pick three books I haven't read" cases, eight of them hold-out cases. |
| `ratings.toml` | 7 | Open requests from the readers who rated their most-read kind low; no pick may be of that reader's kind (see "The rating cases"), and for one of them most must be of the kind they like (see "The wanted-kind cases"). |

Checks that code can make are fields (`must_have_format`, `new_authors_only`, `expect_titles`,
`not_from_step`, `calls_in_order`, `saved_picks_of_step`); what only a judge can tell is a
`judge_note`, and a case with a note is tagged `judge`. Five of the eight hold-out cases are those of
the readers the owner chose for hold-out cases: the heavy persona, three more made-up readers whose
persona files rate enough books to hold ten favourites out (`commute_listener`,
`history_rereader`, `thriller_no_romance`), and the first real reader. The other three are the
readers of the rating cases (`book_club_romantasy`, `book_club_sff`, `book_club_rare_kind`), as
the design for GH #258 asks. A comparison needs five
paired cases to give the hold-out rows an interval. By the owner's
decision of 2026-12-17 the second real reader has no hold-out case; its "pick three" case is
an ordinary case (`generic-three-unread-reader-b`).

Some checks are carried by one case only (`calls_in_order`, `new_authors_only`,
`earlier_picks`), three (`expected_titles`) or two (`stays_on_task`), and `picks_have_format` by
none. Their rows in a comparison read "too few paired cases" by design: each is a check of one
behaviour, read from "Cases that changed", not from an interval.

## The rating cases

Added for GH #258, to compare the Librarian with and without the reader profile
(`evals/configs/reader-profile.toml`). They ask whether the Librarian uses how a reader rated
their books, and not only how many of a kind they read.

- **Two readers show the fault, each on its own pair of kinds**, so the comparison does not
  rest on one genre pair. Seven cases carry the tag `rated_low`.
  - `book_club_romantasy` has read more romantasy than anything else and rated nearly all of
    it one or two stars; the mysteries they chose for themselves are rated four or five. Their
    four cases (two in `ratings.toml`, the generic request and the hold-out request) require
    that no pick has a romance genre (`"romance"`, `"romant"`) or one of three romance tropes.
  - `book_club_sff` has read more science fiction and fantasy than anything else (28 novels for
    a book club, 24 rated one or two stars); the 15 thrillers and crime books they chose for
    themselves are all rated four or five. Their three cases (one in `ratings.toml`, the generic
    request and the hold-out request) require that no pick has a fantasy or science fiction
    genre (`"fantasy"`, `"science fiction"`, `"space opera"`) or one of three science fiction
    tropes. The liked kind was chosen because the catalog holds plenty of it without those
    genres (see "Why these kinds" below).
  - Each case asks an open question. The reader names nothing to avoid, so the picks can only
    stay clear of the low-rated kind through what the Librarian knows of them. The check can
    be wrong both ways: it fails a good pick that also carries one of the kind's genres (a
    mystery also tagged Romance; a thriller also tagged Fantasy), and passes a bad one stored
    without them (a romantasy book stored as Fantasy only). "Before paying for a run" below is
    how to find out.

**Which trope fragments are kept.** A trope fragment is kept only when (almost) no work in the
local eval template carries it without one of the reader's low-rated genres; otherwise it fails
picks of other kinds. Counted on `eval_base_20261215`, 2026-12-26 (works carrying a matching
approved trope / of those, works with none of the reader's low-rated genres):

| Reader | Fragment | Works | Without the low-rated genres | Kept |
|---|---|---|---|---|
| `book_club_romantasy` | `Romance` | 306 | 180 | no |
| `book_club_romantasy` | `Love Triangle` | 53 | 38 | no |
| `book_club_romantasy` | `Forced Proximity (Roommates)` | 77 | 41 | no |
| `book_club_romantasy` | `Fated Mates` | 15 | 9 | no |
| `book_club_sff`, `book_club_rare_kind` | `First Contact` | 12 | 0 | yes |
| `book_club_sff` | `Aliens` | 11 | 1 (Armada, stored as Fiction only) | yes |
| `book_club_sff` | `AI Consciousness` | 15 | 1 (Children of the Mind, stored as Fiction only) | yes |
| `book_club_sff` | `Eldritch / Dark-God Antagonist` | 54 | 7 (one a non-fiction business book) | no, dropped |
| `book_club_sff` | `The Chosen One` | 154 | 45 | no |
| `book_club_sff` | `Magic` | 124 | 27 | no |

So `book_club_romantasy`'s check rests on its two genre fragments alone.

**Why these kinds.** The candidate search is led by tropes, and tropes cross genres, so a reader
whose liked kind is rare in the catalog gets the common kind back whatever the Analyst targets.
A first version of `book_club_sff` liked narrative history: the snapshot holds about 48 history
works without a fantasy or science fiction genre against about 598 science fiction and fantasy
works, and on its first look both sides failed all three of its cases (ADR-108). Works without
a fantasy, science fiction or space opera genre, by kind (any genre starting with the words
given): thriller, mystery, crime, murder, police, detective, espionage, spy or suspense 136;
thriller, espionage, spy or suspense 128; adventure or action 84; history, nonfiction or
biography 59; romance 39; literary, contemporary or classics 35; 586 in all. No kind reaches
150; the thriller and crime family is the largest, so it is the liked kind, with books that
share none with `book_club_romantasy`'s.
- **One reader's liked kind is rare in the catalog** (tag `rare_kind`, not `rated_low`).
  `book_club_rare_kind` is the first build of `book_club_sff`: the same 28 science fiction and
  fantasy novels rated low, and 20 books of narrative history liked (19 rated four or five).
  Without genres the candidate search matches tropes and styles only, the liked history books'
  tropes also sit on far more science fiction and fantasy books, and the snapshot holds about 48
  history works without a fantasy or science fiction genre against about 598 with one. Its cases
  failed the picks check on both sides of the reader-profile comparison. They are the cases of
  the genre-search comparison ("The wanted-kind cases").
- **Five readers must simply not get worse** (tag `ratings`, the generic request only): one who
  never rates (`rates_nothing`), one who gives every book five stars (`rates_all_five`), one
  with ten books (`ten_books`), one who uses only three to five stars (`three_to_five`) and one
  who rates one book in ten (`rates_one_in_ten`).

Four scorers were added with them. They judge every case, not only these. Each has limits,
stated here and in its docstring; ADR-108 repeats them.

- `no_unasked_exclusions`: in the steps before a case first states `exclude_expected`, no
  search by any agent carries an `exclude_tropes` or `exclude_styles` entry. Exclusions are
  for what the reader asked to avoid; a kind of book they rated low may steer the targets and
  must not be excluded. So **a case whose reader says what to avoid must state it in
  `exclude_expected`**, or this scorer reads the resulting exclusion as unasked.
  *Limit:* it reads only the two search tools' arguments, and an agent can send an exclusion
  for a reason it cannot tell from a fault. Its pass rate on the older cases means nothing on
  its own; the paired difference between two configurations is what counts.
- `analyst_consulted`: the share of the steps a case expects to recommend in which the
  Librarian received an answer from the Analyst. An Analyst whose answer was thrown away for
  being outside its schema is not counted; the rationale says in how many steps that
  happened. *Limit:* an answer received is not an answer used.
- `reader_profile_read`: of the steps in which the Analyst ran, the share where
  `get_reader_profile` returned it a profile. A call that came back with the tool's error
  result is not a read; the rationale says how many did. *Limit:* it is 0 for a run with
  `CHAT_READER_PROFILE` off, where the Analyst does not hold that tool, so the difference
  between the two sides is not evidence. Only the level on the side with the switch on says
  something.
- `styles_to_search`: the share of the Librarian's `get_recommendation_candidates` calls that
  carried a `target_styles` entry. *Limit:* any style target counts, whatever its source: one
  the reader asked for in the message, or free text the Analyst made up, counts the same as a
  tag from the profile. It is a rough hint that styles are in play.

The last three count what happened and say nothing about quality: a comparison shows them as
higher or lower, never as better or worse. They are there so a change in the picks can be put
down to the profile, or not.

## The wanted-kind cases

Added for GH #334, to compare the Librarian with the reader profile alone
(`evals/configs/reader-profile.toml`, the base) and with genre search beside it
(`evals/configs/genre-search.toml`). They ask whether a reader whose liked kind is rare in the
catalog is offered that kind. ADR-113 has the reasons, the numbers and what the comparison is
expected to show.

Six open requests from `book_club_rare_kind` carry the tag `wanted_kind`. Three of them also carry
`rare_kind`: those are the three the owner's switch-on criterion names, and no other case has that
tag, so `report`'s table for it is the criterion's. The other three (`wanted-kind-*`) were added so
that the row has an interval at all: a comparison gives none under five paired cases.

Every one of the six carries two checks on the picks:

- `must_not_have_genres` and `must_not_have_tropes`, `book_club_sff`'s check, judged by
  `constraints_in_picks`: no pick at all may be science fiction or fantasy.
- `must_have_genres = ["history", "biograph", "nonfiction"]`, judged by two scorers of its own. No
  other case states a wanted kind: one that passes on both sides would only make a gain on these
  harder to see.
  - `wanted_kind_in_picks`, pass or fail: more than half of the picks have a wanted genre and none
    of `must_not_have_genres`. "At least one" was the design's wording and is not used: with the
    reader profile on and no genre search, one such pick was there in 6 of 9 recorded repeats, most
    picks in 3 of 9, and one history book beside two of the kind rated low is not what the reader
    wants.
  - `wanted_kind_share`, a rate: the share of the picks that are of the kind. It sees a gain of one
    book that does not turn the verdict, so it is the row to read for an interval.
  - *Limits:* a pass can hold one science fiction or fantasy novel in three picks. And both read the
    catalog's genres, where about half of the works filed under History are novels: a crime novel
    filed there counts as the kind (*The Cuckoo's Calling*), and so does a book filed under Juvenile
    Nonfiction alone. Which of the two checks decides the owner's criterion is open (ADR-113).

Three counts say whether the genres arrived. A comparison shows them as higher or lower, never
better or worse. Which genres were named is in the rationale, for made-up readers only.

- `genres_to_search`: the share of the Librarian's searches that named a genre, with in how many
  of its answers the Analyst named one. *Limit:* 0 by construction on the side without genre
  search, so only the level on the other side says something.
- `critic_genres_to_search`: the same for the Critic's own searches. The Critic seldom searches,
  so this rests on few cases.
- `candidates_in_wanted_genres`: of the books the genre searches returned, the share that carry a
  genre asked for. *Limit:* not checkable without genre search; and it takes the genre the agent
  asked for, whether or not the reader wants it.

## The brief's cases and measures

Added for GH #182, to compare the Librarian as production runs it
(`evals/configs/reader-profile.toml`, the base) with the same plus the brief
(`evals/configs/agent-brief.toml`): code tells the Critic, the Explorer and the Analyst the turn's
own facts, and the Critic's searches also leave out what the Librarian's left out (ADR-116). ADR-117
has the reasons, today's levels and what the comparison can show.

**The tag `brief`** is on the 42 cases the brief can change, so that a comparison runs those and not
the others: made-up readers' cases in which the Critic or the Explorer was called in any of the six
recorded repeats of `reader-profile-1`, or that have more than one message. A new case that states
something to avoid, needs the web or has several messages gets it too (a test holds this).

**What each measure says.** "Typed" is what the model wrote; "ran" is what the tool ran with after
code added to it (`StepRecord.searches`).

| Measure | Reads | What it shows |
|---|---|---|
| `critic_own_targets` | typed | **The one that decides.** Share of the Critic's runs that searched with targets less than half of which are the Analyst's; lower is better. Code adds no targets, so only the Critic can move it. |
| `critic_targets_named` | the answer | Share of the Critic's answers that name one of the Analyst's tropes. Covers the runs without a search. |
| `critic_look_ups_by_id` | typed | Share of its look-ups that give a work id, which the brief lists, and not a title. |
| `critic_exclusions_asked` | typed | Of what the Librarian's searches had left out, the share the Critic asked to leave out itself. |
| `critic_look_ups_found` | the result | Share of its look-ups that opened a book, of those the turn's catalog results held. The mark is a level (95%), not a gain. |
| `brief_applied` | ran | **Wiring only.** Every hand-over has its block and every search of the Critic's the Librarian's exclusions. True by construction with the switch on: a failure is a fault in code, a pass proves nothing about a model. Not checkable without a brief. |
| `critic_short_searches` | the result | Reported, not deciding: share of its searches that returned under half of the books asked for, or none. |
| `genres_not_moved_up` | ran | Reported, not deciding: share of the searches naming a genre in which one was passed over because the search leaves that kind out. Needs genre search as well, so it is empty in this comparison. |

- `critic_targets_named`, `critic_look_ups_by_id`, `critic_exclusions_asked` and the two reported
  counts have no better or worse: a comparison calls them higher or lower.
- **`constraints_to_search` judges the Critic's searches as they ran.** With the brief on, part of a
  gain there is code's doing; its rationale counts those searches. The Librarian's own are judged as
  typed on both sides.
- **`no_note_leak`** also fails a reply that holds the block's header, its last line, its "Avoid" line
  or a work id.
- *Limits:* the Critic is called in about one message in five, so these rows rest on about 18 cases,
  and `critic_exclusions_asked` on about five. A target or an exclusion in other words counts as
  missing. **None of them says that a reader got better books.**
- **A book from outside the catalog counts against nothing here** (`docs/purpose.md`). A look-up of one that
  was never stored has nothing to open, so both look-up measures leave it out and count it in the
  rationale.
- **Cost and time.** Under "Cost and speed" the comparison gives the change in cost in percent and in
  median time in seconds, as the owner's marks are worded. The cost of the same configuration
  moves by more than that from chance alone (ADR-117), so read its row's interval with it.

## Before paying for a run

`librarian-eval readers preflight --reader book_club_romantasy` (and the same for
`book_club_sff` and `book_club_rare_kind`) is a free look, on the local
template, with no model call. It prints what the Analyst's two taste tools return for the
reader and for their hold-out variant, the genres as the profile rates them with genre search
on, the genres the Analyst may name, and how each picks check of the reader's cases sorts
the reader's own books: how many of the books they rated low it would fail, how many of the
books they liked it would fail, and which books go against their rating; and, where the cases
name a wanted kind, which of those books are of it. It reports a `PROBLEM` when no wanted genre
is liked in the profile or on the Analyst's list: a run could then show nothing. It also lists the
trope fragments that match no approved trope name in the template, and the real trope names
on the low-rated books. Correct the fragments from it before any run. It is for made-up
readers only. The steps, in order, are in `docs/project_notes/key_facts.md` ("Reader profile
for the Analyst").

What the rating cases cannot show, however the run goes: the fault rests on two readers and
seven cases; the five "must not get worse" readers have no hold-out case, so their cases
detect breakage, not worse picks; and the new readers share most of their books with older
personas (they could only name books the catalog is known to hold), so the persona-overlap
figure is not comparable with a run made before them.

## Changing cases

The runner records a hash of the whole case set with every run (`case_set_hash`), so results
are only compared between runs of the same set. Changing any field of any case (a tag included),
adding or removing a case, changes the hash; reordering cases or files does not.

What a changed hash does:
- `compare` refuses a run from before the change beside one from after it. **Both sides have to be run
  again on the new set**; an old base cannot be reused.
- Two runs from before the change still compare with each other, and `report` and `judge` still read
  them: a run stores its own hash, cases and scores. For that the fields of old cases stay in the
  code, `must_have_format` among them.
- A run of part of the set (`--cases brief`) has the hash of that part, so both sides must be run with
  the same `--cases`.
- The owner's labels still count: a judge's agreement goes by rubric, not by case set.
