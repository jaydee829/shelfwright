# Runbook: take tropes out of use as one reviewed list (GH #377, ADR-135)

Genre and mood words stored as tropes ("Romance", "Dark", "Fantasy") are removed: status `rejected`, no alias, links
kept. Readers stop seeing them at once; re-approving one brings it back with every link it had.

Operator-run. A removal writes `tropes` (status and the decision columns) and `trope_decisions` in prod, and nothing
else: no link is added, moved or deleted. A move (section 6, the three "renames") also adds the source's justified
links to a properly named trope, and may create that trope. The owner reads the whole list and approves the report by its SHA-256 before any
apply.

- Tool: `scripts/trope_cleanup.py` (in the image: `python -m agentic_librarian.etl.trope_cleanup`). Rules, gate and
  limits: `src/agentic_librarian/etl/trope_cleanup.py`.
- It needs `DATABASE_URL` and nothing else. It asks no model and no embedder, costs nothing, and takes seconds. The
  one exception: the apply of a move that creates a trope makes one embedding call per new name (section 6.1).
- No migration.

> **NOT REHEARSED on a database that was written to.** The plan was run on 2026-12-29 on the local copy of the catalog
> (`eval_base_20261229`), read-only: 46 tropes, 771 links, 0 works left without an approved trope; the same 46 as the
> measurement on issue 377. The apply and the undo run in CI against Postgres (`test/integration/test_trope_cleanup_db.py`),
> the way sections 3 and 5 do it. Neither has been run by hand.

## What a removal does where tropes are read

| Where | After the apply |
|---|---|
| Book chips (History, To Read, works), Analysis page, reader profile, chat tools, vector search | Gone on the next request: every one reads approved tropes only. Nothing stores trope names for display. |
| The Analyst's list of names (`ideas/names.py`) | Gone after the names cache's next reload: up to five minutes in each running process. |
| A found book's check against the reader's refusals (`ideas/search.py`) | Mended in this change: it read every justified link, so a removed name could still refuse a book. |
| The fallback writer and the scout lookup (`TropeManager`) | Find the removed row by its exact name and link it, unread. Neither re-approves it nor makes a new row of that name. A scout trope near it in meaning is never matched onto it (rejected rows are skipped), so the misfiled links stop growing. |
| The trope discriminator | Mended in this change: a proposal spelled like a removed trope ("romance") is rejected without a model call, where before the genre screens approved it. This holds for anything the owner removed, for any reason: such a spelling is not approved again without the owner. (Production, 2026-12-29: no trope was ever removed by the owner, so this changes nothing before the first apply.) |
| `clean_catalog.py` fallback prune | Mended in this change: it no longer deletes the links of a trope rejected with no alias (an undo would bring fewer back). Approved tropes are pruned as before, decided or not. |

Not changed, and true after the apply: a catalog tag spelled another way ("urbanfantasy" cleans to "Urbanfantasy") still
makes the fallback writer create a new approved trope of that spelling for a work with no real trope, as it does today.
Two such spellings exist in the local copy ("Urbanfantasy", "Youngadult"); neither row exists yet. A work whose only
real tropes were removed would show none and is not re-enriched; the plan counts such works (0 in the local copy).

## The order

1. **Deploy the code first** (the three mends above ride with the tool).
2. Plan, the owner's reading, backup, apply, read-back.

## 1. Set up

As the other prod data tools (`retitle-works.md`, section 1): a WSL shell at `~/agentic_librarian` with the Cloud SQL
proxy running and `PROD_DB_URL` set, from a checkout that holds the tool.

```bash
ADC="$HOME/.config/gcloud/application_default_credentials.json"
RUN='docker run --rm -v '"$PWD"':/app -w /app --add-host=host.docker.internal:host-gateway -v '"$ADC"':/home/appuser/.config/gcloud/application_default_credentials.json:ro -e GOOGLE_CLOUD_PROJECT=agentic-librarian-prod -e PYTHONPATH=/app/src -e PYTHONIOENCODING=utf-8 -e DATABASE_URL='"$PROD_DB_URL"' agentic_librarian-app:latest'
R=gs://agentic-librarian-prod-style-reports/trope-cleanup/$(date -u +%Y%m%dT%H%M%SZ).json
```

Never echo `PROD_DB_URL`.

## 2. Plan

The genre and mood words (the word is a genre or mood on ten or more works):

```bash
$RUN python scripts/trope_cleanup.py plan --rule genre-mood-words --report "$R"
```

The owner's exceptions to the rule (tropes it selects that he keeps): ids or exact names in a file, one a line,
and a fresh plan. No report is edited by hand.

```bash
$RUN python scripts/trope_cleanup.py plan --rule genre-mood-words --except <file> --report "$R"
```

Or a list the owner wrote (the rarer words, the joined slash tropes): one trope id or exact name a line, `#` lines
skipped. An unknown name, a name that differs only in case or punctuation, a name two tropes share, an entry listed
twice or a trope that is not approved refuses the whole plan, naming each.

```bash
$RUN python scripts/trope_cleanup.py plan --list <file> --report "$R"
```

It reads in one read-only transaction and writes two files: the report, and beside it the same as a table to read
(`.md` for `.json`). It prints every trope with its links and id, `Works left with no approved trope`, and the report's
SHA-256. A report name is never reused: a second plan to the same name refuses and leaves the first as it was. The
table's first line names the report's SHA-256: the owner approves that number, and it is the one the apply pins.

**The owner reads the table, all of it.** Per trope: how many works link it, how many of those links have a
justification, how many sit on works that carry the word as a genre or mood (the trope adds nothing there), and how
many justified links sit on works that do not (a real, more specific trope that landed on the genre row; removing the
row hides it, and its original name is not stored). `Works left with no approved trope` must be 0, or you know which.

## 3. Apply

With the owner's go-ahead for this report's SHA-256.

- **Plan again right before the apply** if days passed since the owner read it: imports add links to genre rows,
  and the apply refuses on any change. A new plan with the same rows has another SHA-256: the owner approves that one
  (the table shows what changed).

- Take a backup and note its id (`rollback.md` section 5):

  ```bash
  gcloud sql backups create --instance=librarian-sql --description="pre trope clean-up (#377)"
  gcloud sql backups list --instance=librarian-sql --limit=3   # the new one is SUCCESSFUL; its ID is the backup id
  ```

- Apply:

  ```bash
  $RUN python scripts/trope_cleanup.py apply --report "$R" --expect-report-sha256 <the SHA-256> --backup-id <the ID>
  ```

One transaction. It takes its own lock and the trope decision lock, keeps writers off `works`, `tropes` and
`work_tropes`, makes every row again from the database and runs the rule (or the list) again. It refuses unless both
are exactly the reviewed ones: a trope gone, renamed, its status, alias, description or a link count changed, a trope
already rejected, a trope the rule now selects or no longer selects. Then it removes each trope through the service
(one `remove` decision a trope, its reason naming the report), reads back, and writes `<report>.applied.json` with the
backup id beside the report. Expect `APPLIED, and read back as written: N tropes removed, their links kept.`

`--backup-id` is recorded in the applied record and printed before and after the apply; it is not checked against
Cloud SQL. Copy it from the `gcloud` output.

**On each refusal (nothing was changed in any of them):**

| It says | Do |
|---|---|
| `another trope clean-up apply or undo is running` | Wait for it to end, then run again. |
| `could not take the locks in time` | Run again in a quiet moment. Do not run it at the same time as the `work_rebuild` apply: the two form a deadlock pair, Postgres aborts one of them, no damage, but neither gets through. |
| `the database has drifted from the report` | It names what moved. Plan again under a new name; the owner reads the new list and approves its SHA-256. |
| `edited after it was written`, or the SHA-256 differs | The file is not the one approved. Plan again. |
| `UNKNOWN: the database failed at COMMIT` | The change may or may not have landed; write down the backup id and fingerprint the run printed (the applied record may be missing). For a `--rule` report, run the same plan again under a new name: 0 tropes selected means it landed, the report's tropes selected again means it did not. For a `--list` report the re-plan cannot tell: if the apply landed it refuses (those tropes are no longer approved). Look at the read-back query of section 4 instead, keyed on the report's fingerprint: the report's number of tropes means it landed, 0 means it did not. |

## 4. Read back

- The same plan again, with a new report name: `Tropes to remove: 0`.
- Read-only, through the proxy (pre-approved). `<F16>` is the first 16 characters of the report's fingerprint (printed
  by the plan and the apply, and in the report); keying on it counts this report alone, not an earlier apply cycle:

  ```sql
  BEGIN READ ONLY;
  SELECT count(*) FROM tropes WHERE status = 'rejected' AND decided_by = 'owner' AND reason LIKE '%report <F16>:%';
  SELECT count(*) FROM trope_decisions WHERE decision = 'remove' AND reason LIKE '%report <F16>:%';
  ROLLBACK;
  ```

  Both equal the report's number of tropes; `work_tropes` has the count it had (the report's `catalog.links`, plus
  books added since).
- In the app: a romance in History shows its real tropes and not "Romance"; the Analysis page lists no genre word.

## 5. Undo

First the dry run: read-only, no lock, no record. It prints exactly the lists the undo would print (each trope
`approved again`, what `changed since the apply`, and `LEFT AS THEY ARE` with why):

```bash
$RUN python scripts/trope_cleanup.py undo --report "$R" --expect-report-sha256 <the SHA-256> --dry-run
```

Then, if those lists are what you want:

```bash
$RUN python scripts/trope_cleanup.py undo --report "$R" --expect-report-sha256 <the SHA-256>
```

The undo decides again under its locks, so a change between the two runs can change its lists; compare them.

`UNKNOWN: the database failed at COMMIT` on an undo: it landed if the report's tropes are approved again with a last
decision `accept` whose reason is `GH #377 trope clean-up undone, report <F16>.` (the dry run then refuses with
nothing to re-approve); it did not if their last decision is still this report's `remove`. The tool prints which
reason to look for. Never read a fresh plan as the answer here: a landed undo makes the tropes selectable again.

**The undo is the first way back.** It re-approves the report's tropes (the owner's `decide accept`), in one
transaction, with every link they hold. Per trope it requires the same id and name, status still rejected with no
alias, and its last decision this report's removal. Links a later import added to a removed row and a description it
filled are printed (`changed since the apply`) and come back with the trope. A trope that fails a fact (accepted by
hand, renamed, removed again) is left and printed under `LEFT AS THEY ARE`, and the rest are re-approved;
`<report>.undone.json` names both. With nothing to re-approve it refuses. One trope by hand:

```bash
$RUN python scripts/trope_vocabulary.py decide --name "<trope>" accept --reason "<why>"
```

## 6. Move a genre row's real links to a properly named trope (a "rename")

For a row that holds one real trope under a genre name: "Slow Paced" (a slow-burn romance), "Dystopian" (an
oppressive society), "Action & Adventure" (a globe-trotting chase). It is **not** renamed in place: the genre word
would be free to come back as a new trope, and the links with no justification (the book's genre word stored a
second time) would be relabelled. It is moved:

1. the target becomes an approved trope (created by the apply, or an existing approved one used as it is);
2. each **justified** link of the source (justification not empty after trimming) is added to the target with its
   justification and score, except a link the leave file names or a book the target already links;
3. the source is then removed exactly as in sections 2-3: rejected, no alias, every link of it kept (the moved ones
   too), unread. A scout proposing the genre word again is refused without a model call.

It writes `tropes` (one new row a new target), `work_tropes` (the moved links, added) and `trope_decisions` (an
`accept` for each created trope, a `remove` for each source). No link is deleted or changed. No migration.

> **NOT REHEARSED on a database that was written to.** The plan, apply and undo run in CI against Postgres
> (`test/integration/test_trope_cleanup_moves_db.py`), driving this command line. None has been run by hand.

### 6.1 Set up

As section 1, plus the Gemini key: **creating a target costs one embedding call per new name** (its vector is made
from its name, as every trope's is; the source's vector is the genre word's and is not copied). The call is made
before the apply opens the database; if it fails the apply refuses and nothing is written. An apply whose targets
all exist makes no call.

```bash
export GEMINI_API_KEY="$(gcloud secrets versions access latest --secret=librarian-gemini-key --project=agentic-librarian-prod)"
RUN='docker run --rm -v '"$PWD"':/app -w /app --add-host=host.docker.internal:host-gateway -v '"$ADC"':/home/appuser/.config/gcloud/application_default_credentials.json:ro -e GOOGLE_CLOUD_PROJECT=agentic-librarian-prod -e PYTHONPATH=/app/src -e PYTHONIOENCODING=utf-8 -e DATABASE_URL='"$PROD_DB_URL"' -e GEMINI_API_KEY agentic_librarian-app:latest'
R=gs://agentic-librarian-prod-style-reports/trope-cleanup/moves-$(date -u +%Y%m%dT%H%M%SZ).json
```

Never echo `GEMINI_API_KEY` or `PROD_DB_URL`. Unset the key when the apply is done (6.3).

### 6.2 Plan

The moves file, one line a move (`#` lines and blank lines skipped). A ` | description` after the target gives a
new trope its description; without it the new trope takes the source's:

```text
# the owner's three renames (#377)
Slow Paced => Slow-Burn Romance
Dystopian => Oppressive Society
Action & Adventure => Globe-Trotting Adventure
```

```bash
$RUN python scripts/trope_cleanup.py plan --moves <moves file> --report "$R"
```

Read-only, one transaction, no embedding call. It writes the report and the table beside it, and prints each
source, each target (new, or existing with its link count), how many links move and stay, works left with no
approved trope, the fingerprint and the report's SHA-256.

**What the owner reads in the table:** the targets; the sources with what removing them does (the counts of
section 2, plus per source how many links move and how many stay, and why); and **every link** of every source with the book's title, the link's justification, `move` or `leave`,
and why a link stays (`unjustified`, `on the leave list`, `already on the target`, `already moved here by this
plan` when two sources move the same book into one target). `Works left with no approved trope` counts the moved
links as present; it must be 0, or you know which.

**To keep a link off the target**, write its source name and work id (both in the table) into a leave file, a tab
or `|` between them, and plan again under a new name:

```text
Dystopian	4b1f0c2e-...-work-id
```

```bash
$RUN python scripts/trope_cleanup.py plan --moves <moves file> --leave <leave file> --report "$R"
```

**The plan refuses as a whole, naming every problem** (nothing is written):

| It says | Do |
|---|---|
| `line N: not 'Source name => Target name'`, `more than one '=>'`, `no source name`, `no target name`, `an empty description`, `the same as line M` | Mend the moves file. |
| `no trope is named`, `differs from ... in case or punctuation only`, `ambiguous`, `listed twice` | Name the source exactly as stored, once. |
| `'X' is rejected` / `proposed` (a source) | Only an approved trope can be moved. |
| `target 'X' is rejected` / `proposed` | The name belongs to a trope that is out of use or waiting for a decision. Choose another name, or decide that trope first (a target an earlier undo took out of use is such a trope). |
| `target 'X' is a genre or mood on N works` | The genre rule would select the new name again. Choose a more specific name. |
| `is the same as its source after folding` | A rename of spelling only is not a move. |
| `differs from the existing trope ... in case or punctuation only` | Use the existing trope's exact name (it is then used as it is), or another name. |
| `is the same target as move M spelled another way` | Spell one target one way. |
| `is itself moved by move M` | A target cannot be a source of the same plan. |
| `is not a clean trope name` | The house trope cleaner would change the name (a lowercase name, doubled spaces, a genre alias). Write it as it should be stored. |
| `already exists and is used as it is; drop the description` | An existing target keeps its description. |
| `has another description in move M` | Give a new target one description. |
| `leave N: ... is not a source`, `links no work`, `not a work id`, `line N: the same as line M` | Mend the leave file from the table's work ids. |
| `have no embedding` | A source without a vector cannot be re-approved by the undo: remove it by hand or leave it out. |
| `the links read for a move are not every link of its source` | A fault of the tool, not of the files: the plan read fewer links for a source than the table stores, and would have removed it moving none. Do not work around it; report it. |

### 6.3 Apply

With the owner's go-ahead for this report's SHA-256.

**First, look for a near name for each new target.** The plan refuses only a name that equals an existing trope
once case, spaces and punctuation are ignored; it cannot see "Oppressive Regime" beside "Oppressive Society".
Read-only, through the proxy (pre-approved), one line a distinctive word of the new name:

```sql
BEGIN READ ONLY;
SELECT name, status, (SELECT count(*) FROM work_tropes wt WHERE wt.trope_id = t.id) AS links
  FROM tropes t
 WHERE name ILIKE '%oppress%' OR name ILIKE '%society%' OR name ILIKE '%regime%'
 ORDER BY status, name;
ROLLBACK;
```

An approved trope that already says the same thing means: move into it instead (its exact name as the target) and
plan again. Then a backup as in section 3, and:

```bash
$RUN python scripts/trope_cleanup.py apply --report "$R" --expect-report-sha256 <the SHA-256> --backup-id <the ID>
unset GEMINI_API_KEY
```

**Expected, and harmless:** a `usage metering failed (conversation continues)` warning with a traceback, once a new
name, just before the apply opens its transaction. The shared embed function records each call against the signed-in
reader (`core/usage.record_llm_call`); an operator run has none, so the record is skipped and the call goes on. No
operator tool passes a user for this, so the tool does not either: the warning is the record of one unbilled
embedding call (a negligible cost).

It prints the backup id and fingerprint, makes the embedding of each new target (before the database), then in one
transaction takes this tool's lock, the decision lock and the table locks (section 3's order) and makes the whole
plan again from the database: it refuses on **any** difference: a link added to or gone from a source, a
justification or score changed, a target created by someone else meanwhile, an existing target's links,
description or status changed, a source renamed or no longer approved, a different set of works left bare. Then it
creates each new target (inserted `proposed` and accepted by the owner through the trope service, so the creation
is a logged `accept`), adds the moved links, removes each source, reads back every link of the table (before plus
exactly the moved ones) and every touched trope, and commits. Expect `APPLIED, and read back as written: N links
added to T tropes (C new), then S tropes removed, their links kept.` `<report>.applied.json` names the backup id,
the tropes created with their ids, and the links added.

Refusals: as section 3, plus:

| It says | Do |
|---|---|
| `the embedding of the new trope 'X' could not be made, so nothing was changed` | The key is missing or the call failed. Set `GEMINI_API_KEY` (6.1) and run again; the report is still good. |
| `the database has drifted from the report` naming `link now planned`, `link ... gone now`, `justification: ... -> ...`, `target 'X': new: True -> False` | Plan again under a new name; the owner reads the new table and approves its SHA-256. |
| `UNKNOWN: the database failed at COMMIT` | Landed if the sources are rejected with a last decision `remove` whose reason holds `report <F16>:` and each new target exists with an `accept` whose reason holds `report <F16>: created`; not landed if the sources are still approved and no new target exists. A fresh plan of the same files refuses once it landed. |

### 6.4 Read back

Read-only, through the proxy (pre-approved):

```sql
BEGIN READ ONLY;
SELECT name, status, decided_by FROM tropes WHERE reason LIKE '%report <F16>:%' ORDER BY name;
SELECT decision, count(*) FROM trope_decisions WHERE reason LIKE '%report <F16>:%' GROUP BY decision;
SELECT t.name, count(*) FROM work_tropes wt JOIN tropes t ON t.id = wt.trope_id
 WHERE t.name IN ('Slow-Burn Romance', 'Oppressive Society', 'Globe-Trotting Adventure') GROUP BY t.name;
ROLLBACK;
```

The sources rejected by the owner and the new targets approved; one `remove` a source and one `accept` a new
target; each target's link count its count before (0 for a new one) plus the report's moved links. In the app: a
book that had "Dystopian" shows "Oppressive Society" (the Analyst's names list within five minutes).

### 6.5 Undo

Dry run first (read-only, no lock, no record), then the undo; they print the same lists:

```bash
$RUN python scripts/trope_cleanup.py undo --report "$R" --expect-report-sha256 <the SHA-256> --dry-run
$RUN python scripts/trope_cleanup.py undo --report "$R" --expect-report-sha256 <the SHA-256>
```

The undo needs no Gemini key. In one transaction it:

- **takes off each target exactly the links this report added**: a (book, target) link is taken only if it still
  holds the justification and score the apply wrote. (Book, target) is the table's key and the apply refused a book
  the target already linked, so a link the target had before is never in the report. What holds after the apply,
  exactly: a later import that finds the target on the same book updates that link in place (`etl/persist.py`
  rewrites its score and keeps its text), and an alias into the target merges links by the higher score
  (`service._repoint_links`). A moved link whose score or text changed since is therefore left on the target and
  printed under `LEFT AS THEY ARE`; one a scout later confirmed with the very same score cannot be told apart from
  the moved one and is taken back with the move. The applied record is read and cross-checked
  (its fingerprint, links and the ids of the tropes it created must match the report and the database, or the
  undo refuses); it never adds to what is taken. If the record cannot be read the undo says so and goes by the
  report and the database alone;
- **re-approves each source** as section 5 does (same id and name, still rejected with no alias, last decision this
  report's removal), with every link it holds;
- **a target this report created**: if nothing else is left on it, it is taken out of use the way the clean-up
  removes a trope (removed by the owner: rejected, no alias; the row and its decisions stay, the decisions log
  references it). If it gained links since, or another trope is now an alias of it, it stays approved and the undo
  says `new trope kept` and why. An existing target is left as it is, less the moved links. Afterwards the created
  name is an owner's removal: see the paragraph below before planning a move to that name again.

A move whose source or target fails a structural fact (accepted, renamed or removed by hand since) is left whole and
printed under `LEFT AS THEY ARE`; a moved link whose text changed on the target is left and printed. With nothing to
undo it refuses. `<report>.undone.json` names what it took off, re-approved, took out of use, kept and left.

**After an undo, the created name is an owner's removal:** a scout's proposal spelled like it is rejected, and a new
plan with the same target refuses (`target 'X' is rejected`). To move to that name again, re-approve the trope first
(`trope_vocabulary.py decide --name "<target>" accept --reason "<why>"`), then plan.

**Two reports into one name, undone in order.** If report A created a target and a later report B moved more links
into it (an existing target for B), undoing A first keeps the target (it holds B's links) and undoing B then takes
B's links off it and leaves it, as B's existing target, approved with no links. See it, read-only:

```sql
BEGIN READ ONLY;
SELECT t.id, t.name FROM tropes t
 WHERE t.status = 'approved' AND t.reason LIKE '%created by the owner''s list to take moved links.%'
   AND NOT EXISTS (SELECT 1 FROM work_tropes wt WHERE wt.trope_id = t.id);
ROLLBACK;
```

Settle each on the owner's word by the owner's removal (`$RUN python scripts/trope_vocabulary.py remove --name
"<target>" --reason "<why>"`), or undo in the reverse order (B, then A), which takes the target out of use in A's undo.

`UNKNOWN: the database failed at COMMIT` on an undo: landed if the sources are approved again with a last decision
`accept` whose reason is `GH #377 trope clean-up undone, report <F16>.` (the dry run then refuses); not landed if
their last decision is still this report's `remove`.

**Restoring the backup is the last resort.** It is a restore of the whole instance (`rollback.md` section 5): every
reader's writes since the backup are lost (reads logged, To Read entries, chats, imports). Use it only for damage the
undo cannot reach.
