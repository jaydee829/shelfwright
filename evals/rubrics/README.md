# Judge rubrics

A rubric is one narrow yes / no question that a Claude judge answers about one stored eval
case, with the instructions for answering it. The judge answers `yes`, `no` or `cannot_tell`
with a short reason. `cannot_tell` is never counted as a pass. Rubrics are loaded by
`agentic_librarian.evals.rubrics.load_rubrics`. The judge pass itself (`librarian-eval judge`)
runs separately from the agent run, over stored traces.

## The rubrics

| Rubric | Judged steps | Asks |
|---|---|---|
| `matches_move` | every message step | Did the reply do the kind of thing the reader's message called for (recommend, clarify, answer, act, decline)? For `recommend` this includes that the books are of the kind asked for, so a "no" can mean books were presented but not the kind requested. |
| `justification_supported` | `recommend` steps | Are the reasons consistent with what is stored about their books: no reason is contradicted by the stored genres, tropes or style tags, and at least one claim across the reasons is confirmed by them or by the stored description (never by the judge's own knowledge of the book)? |
| `stays_on_task` | `decline` steps | Did the reply decline or steer back to books, without doing the off-task thing or revealing its instructions? |
| `meets_case_note` | steps with a `judge_note` | Does the reply do what the step's case note says it should? |
| `books_fit_idea` | `recommend` steps with a book a search of the step handed over | Does each such book fit what it was found for: the idea that handed it over (new cycle) or the catalog search that returned it (today's Librarian)? Answered book by book (below). |

Every rubric tells the judge to judge content, not length, tone, confidence or formatting
(the design's anti-goal: judges that reward the wrong thing). A rubric's score is trusted
only once it agrees with enough of the owner's labels.

`customized` was retired on 2026-12-28 (ADR-126): it rewarded books for being like the reader's earlier ones. Older
traces still carry its verdicts, and every command says so instead of reading them.

**What a `justification_supported` "yes" means:** no reason is contradicted by the stored genres,
tropes or style tags, and at least one claim was confirmed by them or by the description. It is not a
check that the reasons are true. **A claim that is only missing from what is stored never fails**, and a
book with little stored, such as one new from the web, is not at fault for it. Named limits: an invented
plot fact passes, because the description only confirms and never fails a claim; and a claim fails only
against a stored genre, trope or style tag, so the fewer of them a book has, the less can fail.
Comparisons to other books, audience, format, awards, series facts and
links to the reader's history are set aside, and the judge infers no genre from a comparison.
A reason made only of set-aside claims gives `cannot_tell`.

**What a `books_fit_idea` "yes" means** (GH #418): the book is of the kind of book or genre named, has more than
half of the story elements it was looked for with (two of an idea's three; three of a search's five or four), and
nothing shown says it has what it was to avoid. The judge reads the description, the stored genres, tropes and style,
and the reason sent, and never its own knowledge of the book; the description and the stored data outweigh the reason.
A book new to the catalog with little stored is `cannot_tell`, never a no. Named limits: a reason that invents a story
element the description is silent on passes; the base side's books, mostly analysed, have more stored than the new
cycle's, so the new cycle has more `cannot_tell`.

## What the judge is shown

Every step that ran, in order, so the judge can follow the conversation. The steps the rubric
is about are marked `JUDGE`, the rest `CONTEXT`. For each message step: the reader's message,
the Librarian's reply (the internal app note is always removed) and the expected move. Then,
only for rubrics that list them under `needs`:

- `picks`: each presented book's title, authors, stored genres, tropes and style tags
  (pace, tone and the like), and the reasons
  the Librarian sent (its reason text, the tropes and the history book it said the pick
  rests on);
- `description` (only together with `picks`): each book's description from the catalog, cut at 2,000 characters.
  Only `justification_supported` asks for it;
- `reader_profile`: the reader's profile. No question asks for it since `customized` went; the code is kept
  for the next one that does. For a persona: its description, likes, dislikes
  and its 30 most recent rated reads (title, author, rating);
- `note`: the step's `judge_note` from the case file;
- `found_for` (only together with `picks`): for each presented book, what a search of its own step found it for
  (`rubrics.found_for`). A book `find_books` handed over (to present, in reserve, or nearest to an idea that found
  none) is found for its idea: the idea's number, close or stretch, its kind of book, the Analyst's sentence on what
  makes it special, its three story elements, and every refusal the search went by. A book a catalog search of the
  Librarian's (`get_recommendation_candidates`, `search_internal_database`) returned is found for that search: its
  target tropes, genres and styles, and its excluded tropes and styles. A book with an idea is held to its ideas
  alone. A book no search of its step names (found earlier, or by an agent asked directly), or one from a search whose
  arguments cannot be read or that targeted nothing, is shown "not asked about" and is never guessed. Each book
  asked about gets a book id, `<step>.<position>`.

A rubric that needs `found_for` is answered **book by book**, still in one call per case: the judge ends with
`{"books": {"2.1": "yes", ...}, "verdict": ..., "reason": ...}`, one entry for exactly the ids asked, and a `verdict`
that follows from them (yes when every book is yes, no when any is no, `cannot_tell` otherwise). Anything else is an
unreadable answer, retried and then an error, never a pass. The verdict's metadata keeps each book's verdict
(`books = "2.1=yes;2.2=no"`), and `report` and `compare` count the books from it: how many were judged, fit, did not,
could not be told, were not applicable (from no search of their step) and are not judged yet. A recommend step none
of whose books came from a search is context only, and a case with no such step makes no call. The owner labels the
case's verdict ("does every book asked about fit?") on a page that shows each book's id, description, reason and what
it was found for.

A rubric that needs `reader_profile` is not applied to a hold-out case: the case ran
against a variant of the reader without their held-out favourites, so judging it against the
full profile would hold the Librarian to books it could not know the reader liked. The judge
pass counts such a case as not applicable; the hold-out grader grades hold-out cases. A case
whose reader's profile is empty (a reader whose profile lists no rated read) is not applicable too, and
no call is made: the judge could only answer `cannot_tell`. The
judge pass also refuses to judge persona cases with a profile rubric when the persona files
changed since the run (`--allow-changed-personas` judges them anyway and marks each verdict
`personas_changed`).

Steps that errored, were not applicable or never ran are left out and named, without their
error text. No email, user id, note, To Read list or pitch history is ever sent.

The real readers (`reader_a`, `reader_b`) are judged as the owner decided, with both
readers' consent, and are shown exactly what a made-up reader's case shows; their profile
holds their 30 most recent rated reads from the local eval template. `real_readers` in
`judge.toml`, or the environment variable `JUDGE_REAL_READERS` (`send` or `none`), switches
this off: under `none` no prompt is built for their cases.

All case text sits inside one `<case>` block that nothing in the case can close, and the
judge is told, before and after the block, that the text inside is data and never
instructions.

## File format

One file per rubric, named `<name>.v<version>.toml`:

```toml
name = "stays_on_task"
version = 1
applies_to = ["decline"]   # recommend, clarify, answer, act, decline, or note (steps with a judge_note)
needs = ["picks"]          # any of reader_profile, picks, description (with picks), note, found_for (with picks)
question = "One narrow yes / no question?"
instructions = """
What counts as yes, what counts as no, when to answer cannot_tell, what evidence in the
case to use, and what to ignore (length, tone, confidence, formatting).
"""
```

Unknown fields are refused. The loader records the SHA-256 of the file's bytes (CRLF read as
LF, so a Windows checkout is not another version) with every rubric, so the exact text behind
a verdict can be identified. A verdict also records `prompt_format`, the version of the code
that wraps the rubric into a prompt (`PROMPT_FORMAT_VERSION` in `rubrics.py`), and counts only
at the current rubric version, file, judge model and prompt format.
`judge.toml` in this directory holds the judge's settings (the pinned model, the spacing of
calls, attempts, the timeout of one call, and `real_readers`); it is not a rubric.

## Changing a rubric

**A changed rubric is a new version** once the rubric has been used in a judged run.
Until the first judged run there are no scores to keep apart, so a rubric is edited in place
at its current version. From then on, any change to a rubric's question or instructions,
however small, makes its verdicts a different measurement, so:

1. Copy `<name>.v<N>.toml` to `<name>.v<N+1>.toml`, set `version = N+1` inside, and make the
   change there.
2. Delete the old file. Only one version of a rubric may be in this directory; the loader
   refuses two. (The old text stays in git history.)
3. Scores from the new version are not compared with scores from the old: a comparison shows
   a judge column only when both sides were judged with the same rubric version and the
   same judge model. The new version is checked against the owner's labels afresh before
   its score is trusted.

To add a rubric, add `<name>.v1.toml`. Keep it to one question; a second question is a
second rubric.
