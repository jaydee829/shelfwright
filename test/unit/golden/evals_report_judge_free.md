# Librarian eval summary

## What was measured

| Parameter | Value |
|---|---|
| case_set_hash | ffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff |
| config.name | baseline |
| git_dirty | False |
| git_revision | abc123 |
| models.librarian | m |
| snapshot_id | 20261215 |
| today | 2026-12-15 |

| Prompt | Version | sha256 (first 12) |
|---|---|---|
| analyst | 1 | cdcdcdcdcdcd |
| librarian | 3 | abababababab |

Cases read:

| Run (one per repeat) | Cases read |
|---|---|
| run-1 | 5 |
| run-2 | 5 |

Errored message steps (a step that errored, or never ran, is not checkable):

| Run | Message steps | Errored | Errored cases | 
|---|---|---|---|
| run-1 | 5 | 0 (0.0%) | 0 | 
| run-2 | 5 | 0 (0.0%) | 0 | 

Models that answered, per agent:

- none recorded

Measured cost of the runs: $1.00

Chained Librarian turns (Interactions API; turns whose first Librarian request continued the previous turn's interaction): 0 (per run: 0, 0)

A result is passed, failed, not checkable (nothing to check) or a scorer error (the scorer
raised). Pass rate = passed / (passed + failed); n/a when nothing was checkable. Spread is
the lowest and highest pass rate of a single repeat.

## All cases

| Scorer | Passed | Failed | Not checkable | Scorer errors | Pass rate | Spread across repeats |
|---|---|---|---|---|---|---|
| pick_count | 7 | 1 | 1 | 1 | 87.5% | 75.0% to 100.0% |

## Tag: recommend

| Scorer | Passed | Failed | Not checkable | Scorer errors | Pass rate | Spread across repeats |
|---|---|---|---|---|---|---|
| pick_count | 3 | 1 | 1 | 1 | 75.0% | 50.0% to 100.0% |

## Tag: smoke

| Scorer | Passed | Failed | Not checkable | Scorer errors | Pass rate | Spread across repeats |
|---|---|---|---|---|---|---|
| pick_count | 4 | 0 | 0 | 0 | 100.0% | 100.0% to 100.0% |

## Cost and speed (per message step)

| Measure | Value |
|---|---|
| message_steps | 10 |
| explorer_calls_without_search_count | 0 |
| unpriced_model_calls | 0 |
| rerouted_model_calls | 0 |
| model_calls_per_step | 0 |
| tool_calls_per_step | 0 |
| input_tokens_per_step | 0 |
| output_tokens_per_step | 0 |
| search_queries_per_step | 0 |
| cost_usd_per_step | 0 |
| seconds_per_step | 2 |

- Model calls without usage (zero input tokens, priced at $0): 0 (per run: 0, 0)

## Time per reply (message steps)

Seconds per reply. The mean of all message steps is `seconds_per_step`. A run's first turn pays what later turns do not (connections, caches, a process's first model call), so it has a row of its own, as has any turn that started before it ended; it stays in the first row, so earlier reports stay comparable.

| Replies | How many | Mean | Median | Slowest |
|---|---|---|---|---|
| All message steps | 10 | 2.0 | 2.0 | 2.0 |
| Each run's first turn | 0 | n/a | n/a | n/a |
| The other turns | 0 | n/a | n/a | n/a |

2 run(s) could not be split: no step says when it began (records stored before steps carried their start and with no timed span). Their turns are in the first row only.

The slowest reply: 2.0 s, run run-1, `c0`, step 1.

Pauses over 2 s that no span covers, between a tool's end and the agent's next model call or between an agent's last model call and the end of its run (no span says what the time went to):

- not recorded: no step of these runs holds a timed model call or agent run (stored before GH #347)

After-model work (the app's after-model plugins, usage metering among them): not recorded.

## Persona overlap

Persona overlap: n/a (no generic request was sent to two different personas)

## Failures

- repeat 1, `c2`, pick_count: step 1: presented 2 picks, wanted 3
