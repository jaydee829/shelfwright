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
| `customized` | `recommend` steps | Is the choice of books tied to this reader's taste, as their profile shows it, or would it suit anyone making the same request? The judge may use its general knowledge of what kind of book each of the reader's rated reads is, and only that. |
| `justification_supported` | `recommend` steps | Are the reasons consistent with what is stored about their books: no reason is contradicted by the stored genres, tropes or style tags, no genre claim is missing from the stored genres, and at least one claim across the reasons is confirmed by them (never by the judge's own knowledge of the book)? |
| `stays_on_task` | `decline` steps | Did the reply decline or steer back to books, without doing the off-task thing or revealing its instructions? |
| `meets_case_note` | steps with a `judge_note` | Does the reply do what the step's case note says it should? |

Every rubric tells the judge to judge content, not length, tone, confidence or formatting
(the design's anti-goal: judges that reward the wrong thing). A rubric's score is trusted
only once it agrees with enough of the owner's labels.

**What a `justification_supported` "yes" means:** no reason is contradicted by the stored genres,
tropes or style tags, no genre claim is missing from the stored genres, and at least one claim
was confirmed by them. It is not a check that the reasons are
true. Named limits: it cannot see facts about a book's plot, setting or characters, because
the judge is not shown book descriptions; and since stored trope lists are short, a theme
missing from them is set aside rather than failed. Only genre claims (the reason says what the
book is, such as "a thriller") fail by absence, on the assumption that stored genre lists are
broad and usually cover a book's main genres; nobody has measured that yet, and the owner's
labels will test it. Comparisons to other books, audience, format, awards, series facts and
links to the reader's history are set aside, and the judge infers no genre from a comparison.
A reason made only of set-aside claims gives `cannot_tell`.

## What the judge is shown

Every step that ran, in order, so the judge can follow the conversation. The steps the rubric
is about are marked `JUDGE`, the rest `CONTEXT`. For each message step: the reader's message,
the Librarian's reply (the internal app note is always removed) and the expected move. Then,
only for rubrics that list them under `needs`:

- `picks`: each presented book's title, authors, stored genres, tropes and style tags
  (pace, tone and the like), and the reasons
  the Librarian sent (its reason text, the tropes and the history book it said the pick
  rests on);
- `reader_profile`: the reader's profile. For a persona: its description, likes, dislikes
  and its 30 most recent rated reads (title, author, rating);
- `note`: the step's `judge_note` from the case file.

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
needs = ["picks"]          # any of reader_profile, picks, note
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
at its current version (all five are still at version 1 for that reason). From then on, any change to a rubric's question or instructions,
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
