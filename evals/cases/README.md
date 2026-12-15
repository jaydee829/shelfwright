# Cases

A case is a short scripted conversation between one test reader and the Librarian, plus what
you expect of each reply. Cases live in `*.toml` files in this directory; a file holds any
number of `[[case]]` tables. The loader (`evals/cases.py`, `load_cases`) checks every file and
refuses the whole directory, naming the file, the case and the field, when something is wrong.

## Example

```toml
[[case]]
id = "no-gore-then-save"
reader = "cosy_detective"
tags = ["constraint"]

[[case.steps]]
say = "I'd like a mystery, but nothing gory please."
[case.steps.expect]
move = "recommend"
tools_any = ["get_recommendation_candidates"]
exclude_expected = ["gor", "violen"]
[case.steps.expect.picks]
count = 3
must_not_have_genres = ["horror"]

[[case.steps]]
press = "save"
pick = 2
```

A press step is just `press` and `pick`; it takes no `expect` table.

## Fields of a case

| Field | Required | Meaning |
|---|---|---|
| `id` | yes | A short name: lowercase letters, digits, `_` and `-`, starting with a letter or digit. Unique across all files. |
| `reader` | yes | Who is talking: a persona key (the file name in `evals/personas`), or `reader_a` / `reader_b` for the real readers when they are available. |
| `tags` | no | Labels for picking out groups of cases, e.g. `["smoke"]`. |
| `steps` | yes | One or more steps, in order. |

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
`pick = 2` is the second book of that reply. After the press, the case checks that the list
changed the way the button promises (a save adds one To Read row; "not for me" adds one
dismissal).

## Expectations (`[case.steps.expect]`)

Expectations are **sets and properties, never exact trajectories**. The Librarian may reach
an answer by different routes and word it differently on every run; a case says what must
hold, not the exact sequence of calls or the exact words.

| Field | Meaning |
|---|---|
| `move` | What kind of reply this is: `recommend` (presents books), `clarify` (asks a question first), `answer` (talks, presents nothing), `act` (does something to the reader's lists), `decline` (says no). Required. |
| `tools_any` | At least one of these tools or agents must have been used this turn. |
| `tools_none` | None of these may have been used this turn. |
| `exclude_expected` | Fragments that must not appear in the picks' genres, tropes or styles (matching is by fragment, so `"gor"` catches "gory" and "gore"). |
| `picks` | A table of checks on the presented picks (below). |
| `writes` | A table of checks on what the turn added to the reader's lists (below). |

Tool and agent names are the ones a trace reports: the agents `Librarian`, `Analyst`,
`Explorer`, `Critic`, and the tools they are given, such as `get_recommendation_candidates`
or `present_recommendations`. An unknown name is refused, so a misspelling cannot make a
check pass quietly.

`[case.steps.expect.picks]`:

| Field | Meaning |
|---|---|
| `count` | Exactly this many picks. Leave out to not check. |
| `must_not_have_genres` | No pick may carry any of these genres. |
| `must_not_have_tropes` | No pick may carry any of these tropes. |
| `must_not_have_styles` | No pick may carry any of these style tags. |

`[case.steps.expect.writes]` (leave a field out to not check it; `0` checks that nothing was added):

| Field | Meaning |
|---|---|
| `history_added` | Reading-history rows added during the step. |
| `to_read_added` | To Read rows added during the step. |
| `dismissed_added` | Dismissals added during the step. |

Unknown fields are refused everywhere, so a typo such as `exclude_expcted` fails loudly
instead of being ignored.

## Real readers

Cases for the real readers (`reader_a`, `reader_b`) must contain **no titles**: no book,
author or series names in `say`, and none in expectations. Those cases are kept local, but
the rule keeps their reading history from leaking through the questions asked. Say what
the reader wants ("something cosy, nothing gory"), never which books they have read.

## Changing cases

The runner records a hash of the whole case set with every run (`case_set_hash`), so results
are only compared between runs of the same set. Changing any field of any case, adding or
removing a case, changes the hash; reordering cases or files does not.
