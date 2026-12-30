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
| `books_fit_idea` | `recommend` steps with a book a search of the step handed over for story elements | Does each book asked about have the story elements it was looked for with (of the idea that handed it over, new cycle; of the catalog search that returned it, today's Librarian), and nothing it was to avoid? Answered book by book (below). |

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

**What a `books_fit_idea` "yes" means** (GH #418): the book has more than half of the story elements it was looked for
with (two of an idea's three; three of a search's five or four), and nothing shown says it has what its search was
asked to avoid. The kind of book, the idea's sentence and a search's genres and style are context, not the test. A
story element counts only when the description or the stored genres, tropes or style show it; the reason sent is never
evidence by itself (a book only the reason speaks for is `cannot_tell`), a shelf label such as "Fiction" names nothing,
and the judge never uses its own knowledge of the book. A book new to the catalog with little stored is `cannot_tell`,
never a no. Named limit: the base side's books, mostly analysed, have more stored than the new cycle's, so the new
cycle has more `cannot_tell` (each side's count is printed).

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
- `found_for` (only together with `picks`): for each book presented at a step the rubric applies to (never at
  another step: an id the judge is not asked for would make its answer unreadable), what a search of that step found
  it for (`rubrics.found_for`). A book `find_books` handed over (to present, in reserve, or nearest to an idea that
  found none) is found for its idea: its three story elements and what the Librarian passed that call in `avoid`, then
  as context the idea's number, close or stretch, its kind and the Analyst's sentence. A book a catalog search of the
  Librarian's (`get_recommendation_candidates`, `search_internal_database`) returned is found for that search: its
  target tropes and its excluded tropes and styles, then as context its target genres and styles. Neither side is sent
  the refusals code carried over from earlier turns. A book with an idea is held to its ideas alone. Only an idea or
  search that names story elements gives something to judge; every other book is shown "not asked about", with why
  (`rubrics.NOT_ASKED`): from a search or idea that looked for no story element, found by a search of an earlier step,
  or from no search at all (the Explorer asked directly, say). Each book asked about gets a book id, `<step>.<position>`.

A rubric that needs `found_for` is answered **book by book**, still in one call per case: the judge ends with
`{"books": {"2.1": "yes", ...}, "verdict": ..., "reason": ...}`, one entry for exactly the ids asked, and a `verdict`
that follows from them (yes when every book is yes, no when any is no, `cannot_tell` otherwise). Anything else is an
unreadable answer, retried and then an error, never a pass. The verdict's metadata keeps each book's verdict
(`books = "2.1=yes;2.2=no"`). `report` and `compare` print, per side, a table: books judged fit of those judged; of all
books at the steps asked about (not asked, not judged and cannot tell counted as not fitting); judged not to fit; could
not be told; not judged yet; not applicable by each reason; books by the number of story elements looked for (1, 2,
3 or more); books presented. `compare` reads the gap by a paired bootstrap over cases of each case's share. A recommend
step none of whose books is asked about is context only, and a case with no such step makes no call.

**The owner labels one book a case.** A book's share decides the mark, so each queued trace's view marks one book
with ★, chosen among the books asked about by a hash of the trace id (`rubrics.starred_book`), and the question asks
about that book alone; `agreement` compares the answer with that book's own verdict from `books`. This question's
views are never served from the run-time evidence span, since only the trace id chooses the mark.

**Where the owner reads it: local reading pages** (GH #418). MLflow 3.18.1's review pane shows neither the mark nor what
a book was found for, and the trace tags are reachable only through "View full trace", in a pop-up card that does not
scroll, beside the judge's verdict. So for this question `label` also writes one static HTML page per queued case and an
index, under `~/.shelfwright-eval/label-pages/<queue name>-<queue id>/` (the id because a queue's name repeats across
experiments), and prints the index's path. A page is built from the
judge's input itself, never from the stored tags: the owner's question, the case and its ★ book, then every step (the
reader's message, the Librarian's reply, each book's block: what it was found for, reason, stored genres, tropes and
style), the ★ book highlighted with its description directly under it and the other descriptions folded. It holds
nothing of the judge's answer, loads nothing from elsewhere, and links to that trace's item in the review queue ("Answer
in MLflow") and to the previous and next case. To use it: open the index, read a case's page, answer in MLflow's review
pane through the page's link; before answering, do not open "View full trace", "Assess" or the Traces list (they show
the judge's verdict); label on a desktop browser (the review pane does not fit a phone). For a queue already made:
`librarian-eval label <run ids> --pages-only` rewrites the pages of every queue of the runs' experiment that asks this
question, and writes nothing to MLflow. The pages are never written inside a git repository.

Both commands write the pages of every trace in the queue, not only those a call added, in order of trace id: never in
the order the sample was chosen, which rotates over the judge's verdicts (yes, no, cannot tell), so a page's number
says nothing of the judge's answer. A trace added later can renumber the pages. When a queued trace cannot get a view
from the runs named (its run was left out), the command refuses, names the runs to add, and writes or removes no page
of that queue.

The view is also still written as trace tags in reading order (`eval.review.books_fit_idea`, then `.02`, `.03` ...): a
head, one part per step, one per book's description, a part longer than MLflow serves back of a tag split into more
tags. MLflow 3.18.1 stores 8,000 characters of a tag but serves 4,096 (`MAX_CHARS_IN_TRACE_INFO_TAGS_VALUE`, applied by
`TraceInfo.to_proto`); until GH #418 six queued views had a step part cut there when read. The tags are no longer the
reading route.

**Caveats of `books_fit_idea`, in plain words** (the review of PR #428):
- Today's side's books carry the very tags its catalog search ranked them on, so its story elements are often shown by
  the stored data; the new cycle's books, mostly new to the catalog, have only a description. A low share with many
  "could not be told" means "not shown", not "does not fit". Read the rows "fit among the books decided" and "could
  not be told" beside the share.
- An idea always names three story elements, a catalog search one to five: the bar is "more than half" on both, but
  the mix differs; the rows by number of story elements show it.
- In `pick_count`, "another" or "a few more" names no number, so two to four pass.
- About twelve labels of one book each show broad agreement only (10 of 12 agreeing is roughly 55 to 95%); they cannot
  show that the judge leans against one side.
- The owner answers in MLflow's review page, whose "View full trace", "Assess" and Traces list show the judge's
  verdicts: read the case's page and answer before opening any of them (`label` prints this for the question).
- The pages are in trace-id order; the review pane may list the items in another order, and each page's link opens its
  own item (the page also shows the trace id).
- A page shows the case id, which the judge was not shown and which can hint at what the case is about (so did every
  earlier view of the evidence).
- If writing the pages fails after `label` made or added to the queues, `label` stops there with the queues made: run
  `librarian-eval label <all the queue's run ids> --pages-only` to write the pages.
- `--pages-only` shows the question as the code words it now (`labels.OWNER_QUESTIONS`), not the text stored in MLflow's
  label schema; they differ only if the wording changed after the queue was made.
- A user name or password in the tracking URI is left out of the pages' links.
- The same case can appear twice in a queue, once per side of a comparison (two traces, two pages).
- Rewriting a view deletes the higher-numbered tags an earlier, longer view left on a queued trace.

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
