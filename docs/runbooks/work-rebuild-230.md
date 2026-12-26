# Runbook: rebuild a work's details from a fresh scout (GH #230, ADR-109)

Operator-run, after the PR that adds the tool is merged. It writes to prod (the named works,
their trope links, their style rows and their editions' details), so the owner approves the
reviewed report, by its SHA-256, before the apply, and approves the queue step separately. The
prod dry run needs the owner's go-ahead too: it spends Hardcover requests on the key production
shares.

- Tool: `scripts/rebuild_work_details.py` (rules, classes and residuals in
  `src/agentic_librarian/etl/work_rebuild.py`; `--help` lists every option). Also runnable as
  `python -m agentic_librarian.etl.work_rebuild`.
- What it is for: works that hold another book's details. The author-credit repair (ADR-082)
  already removed the wrong Author link from each; their year, description, genres, moods,
  tropes, style tags and edition details still describe the other book. Nothing in the app
  refreshes an existing work, so this tool does it for the works an operator names.
- No migration. No model is called by the dry run or the apply. Only the dry run talks to a
  source; the apply re-plans from the answers recorded in the report and makes no request to
  any source. The queue step sends Cloud Tasks only, through the app's own enqueue.

> **Section 1 REHEARSED on 2026-12-26 (UTC) on a throwaway local copy; nothing after it has
> run against prod.** What was executed, by an operator, from the main checkout at `8fd928f`:
> a fresh eval catalog snapshot of prod (`db snapshot --dry-run`, `--yes`, `db restore`:
> catalog tables only), a copy `rebuild_rehearsal` of it, the dry run on the copy (17 works, live
> Hardcover, Google Books and Open Library on the key production shares), the apply on the copy
> pinned to the printed SHA-256, section 5's verify snippet against the copy, a second dry run
> with the same checkpoint, and dropping the copy and the new template. What was printed and
> measured is under section 1, "As it was run on 2026-12-26".
>
> NOT executed, anywhere: sections 2 to 7 against prod (dry run, apply, verify, queue); the
> queue step against any database (with the queue settings unset it refuses, `the queue is not
> configured`: read in the code, not run); a deep pass or edition fill on a rebuilt work; the
> undo; the `twin` and `pending_merge` classes on live data (the snapshot has no
> `detected_duplicates` rows and no twin among these works); `kept` counts other than zero (the
> copy has no reader rows); a refusal on drift against a real catalog.
>
> Executed by the author before the rehearsal, on a Windows host with no database and no network source:
> - the unit tests (`test/unit/test_work_rebuild.py`, 137 tests): planning, the safeguard (a thin
>   record, another edition and its override, a twin, a work waiting for a merge, a format-less edition),
>   drift in every reviewed field, the report's hash and its refusals, the input file, the
>   checkpoint, the asking with fake sources (pacing, budget, a failure never read as "no
>   record"), the scout list (three catalog sources, no model client built), the apply's
>   statements compiled for Postgres, the queue's plan and schedule, and the command line
>   (dry run, second dry run from the checkpoint, report never overwritten, apply pinned to
>   its SHA-256 and to its database) with the database read replaced.
>
> Executed only in CI (the PR's checks), never locally: `test/integration/test_work_rebuild_db.py`
> (`db_integration`, 18 tests), the real dry run, apply, drift refusals (a field, a contributor,
> an edition, a trope, a style re-scout, a narrator link, a deep-pass stamp), the refusal of an
> edited report (unhashed edit, display-only edit, answer edit with its hash recomputed), a twin
> and a pending merge, and the queue, against Postgres with fake sources.
>
> Read each command before running it and stop at the first output that is not what the step
> says to expect.

## What is planned and what is only reported

Every named work gets exactly one class. The report repeats these (`classes`).

| Class | Meaning | Apply |
| --- | --- | --- |
| `rebuild` | A source the wrong-book guard accepts lists the work's Author credit, and Hardcover is one of them; every source answered; the fresh record has a description and at least one genre, and differs from what is stored. `probably_same_book: true` marks one with the same year whose description overlaps strongly (see section 3). | Replaces the four fields, deletes the trope links and the style rows of the work and its editions, clears each edition's ISBN, page count, length, date and narrator links (not an edition with no format), resets the deep-pass stamp. |
| `thin_record` | Found, but Hardcover is not among the sources behind the credit, or Hardcover's own record has no real description (at least 40 characters and 6 words, and no placeholder such as "No description available."), or no genre is more than a broad label (the cleaner's umbrella "Fiction", plus this tool's "Nonfiction", "Non-Fiction", "General", "Literature", "Books", "Fiction & Literature"). `thin_because` names each. | Nothing: one thin source must not wipe a work. |
| `possible_other_edition` | The fresh record looks like another edition (an adaptation, an illustrated or comics edition): it credits a creative role the work does not have (an adapter, illustrator, artist, penciller, inker, colourist or letterer; not a translator, editor, narrator or cover artist, which the novel's own editions carry), or one of its sources has a comics, graphic-novel or manga genre (whatever the work's stored genres say: they are the details under suspicion, and a novel stored with its adaptation's details already carries "Comics"; a role the work already has is not a trigger, because the owner's repair set the contributor links and they are trusted), or Hardcover's and Open Library's first-publication years are more than 2 years apart (Google Books' date is a volume's, often a reprint's, and is not compared). `other_edition_because` names each. It cannot see an abridgement or a foreign edition with the same roles and genres. | Nothing, unless the works file says the work IS that edition (`accept-other-edition`, below). |
| `twin` | Another work has exactly this title and a contributor named exactly as one of its Author credits (`twins`). The deep pass finds its work that way and could land on the twin. | Nothing. Settle the pair with the works merge first. |
| `pending_merge` | `detected_duplicates` names the work (`pending_merge_with`). | Nothing. |
| `already_matches` | Found, and the stored details equal the fresh record. | Nothing. |
| `not_found` | No source the guard accepts lists any of the work's credits. | Nothing ("not found, left as it is"). |
| `ambiguous` | Two credits lead to two different Hardcover books. | Nothing. |
| `fresh_record_empty` | Found, but no year, description, genre or mood. | Nothing. |
| `source_failed` | A source did not answer. | Nothing; the next dry run with the same checkpoint asks again. |
| `no_author_credit` | No Author credit. Never asked. | Nothing. |
| `stale_answer` | Title or credits changed since the answer was recorded. | Nothing. |
| `not_asked` | No answer (the run stopped before it). | Nothing. |
| `work_gone` | Named but no longer in the catalog. | Nothing. |

**How a work is found** (read this twice). It is asked under each of its Author credits as
stored, in name order, at most three. A credit is found only when a source's record passes
the scouts' wrong-book guard AND lists that credit (`ScoutManager.supporting`, the write
path's rule). A record that lists nobody does not count. The fresh record is the app's own
merge of only the records behind the chosen credit (the one most sources stand behind; the
earlier name between equals).

**What the apply never changes:** the work's id and title, its contributors (the Author
credits are the owner's repair's; ADR-109), its editions' ids and formats, reading history,
To Read rows, suggestions, import rows, series links, the trope rows themselves, narrator
rows, and the authors' own scouted style. The report says, per work, how many of each it
keeps.

**What the apply deletes** is counted per work under `deleted` and copied in full under
`archive`: the old details and deep-pass stamp (`works`), the trope links with their scores
and justifications (`trope_links`), the editions' old details (`editions`), the narrator
links (`narrator_links`), and every style tag and scout record of the work and its editions.

## Cost and time

Arithmetic from the code, not measured.

- **Dry run, per work, per Author credit asked**: Hardcover 2 requests (at worst 4, when it
  refuses the book query and the scout asks thinner ones), Google Books 1, Open Library 2.
  A work with one credit: 5 requests, at worst 7. Free: the catalog sources are not billed,
  and no model is asked. The Hardcover key allows 60 requests a minute and 5,000 a day, both
  shared with production; at the default pace (`--request-interval 3`, at least 2) the dry
  run takes 20 a minute while it asks (30 at the floor), leaving production 40. Seventeen
  works with one credit each: 34 Hardcover requests (at worst 68), about 2 minutes of
  asking (at worst 4). Open Library makes 1 request, not 2, for a credit its search finds
  nothing for.
- **Measured** (rehearsal, 2026-12-26): the 17 works of GH #230 carry 21 Author credits (four
  works have two). Hardcover 42, Google Books 21, Open Library 39 (3 credits found nothing
  there); 2 minutes 17 seconds from start to report, at `--request-interval 3`. No 429 and no
  key error.
- **Apply**: no request, no model. One transaction of a few statements per work.
- **Queue**, what the tasks then cost:
  - each edition fill: Hardcover 2 requests (at worst 18), and for an audiobook one grounded
    model call (two when the schema is refused);
  - each deep pass: about 2 cents (the owner's figure for the trope pass), plus for a work
    whose first edition is an audiobook the audiobook model call;
  - each completed deep pass requests the style scout for the work's subjects that have no
    scout record: the work itself and its audiobook editions (this tool deleted their
    records), usually not the authors or narrators (they keep theirs). Up to eight model calls
    a subject; `style-rescout.md` §3 puts a subject at roughly 1 to 6 cents and about 3
    grounded search queries (5,000 a month are free across the account).
  - **Expected**, 17 works with two editions each, one an audiobook (arithmetic): about $0.35
    of deep passes, $0.35 to $2 of style scouts, a few cents of audiobook calls; about 100
    grounded queries. **About $0.70 to $2.40.**
  - **Worst case** (arithmetic): a deep pass that finds nothing is answered 503 and
    delivered again, up to nine runs, each paid (about 18 cents a work). It reads
    `work.editions[0]`, in no fixed order, so a work with an audiobook edition can add the
    audiobook model call to every run. A pass that does succeed requests the style scout for
    the work, its audiobook edition and any narrator row the fill created (up to about 6 cents
    each, 3 subjects: about 18 cents). So a work costs at most about 20 to 25 cents either way,
    and 17 works **about $3 to $6**. A second `--queue` before the first one's tasks have run
    queues everything again and doubles it.
  - Over the daily budget a pass is deferred to the next UTC day, not paid twice.
- **Time without tropes** (the residual, ADR-109): from the apply until each work's deep
  pass has run. With the queue step run straight after the apply and the defaults, fills
  start at once, one every 30 s; the first deep pass starts 10 minutes after the last fill,
  then one a minute. For 17 works with 34 editions: about 17 minutes of fills, 10 minutes,
  and 17 minutes of deep passes, so roughly 45 minutes until the last work has tropes again.
  If the queue step is not run, the works stay without tropes until someone queues them.

## Where it runs

As the other prod data tools (`series-links-backfill.md`, `narrator-repair.md`): a plain WSL
shell at `~/agentic_librarian` with the Cloud SQL proxy running and `PROD_DB_URL` set
(`lift1-multi-user-rollout.md` §3 steps 1 and 2), the tool docker-wrapped, from a checkout
that contains it. Keys are read into the shell only and passed by name:

```bash
: "${PROD_DB_URL:?not set}"
export HARDCOVER_API_KEY="$(gcloud secrets versions access latest --secret=librarian-hardcover-key --project=agentic-librarian-prod)"
export GOOGLE_BOOKS_API_KEY="$(gcloud secrets versions access latest --secret=librarian-google-books-key --project=agentic-librarian-prod)"
ADC="$HOME/.config/gcloud/application_default_credentials.json"
RUN='docker run --rm -v '"$PWD"':/app -w /app --add-host=host.docker.internal:host-gateway -v '"$ADC"':/home/appuser/.config/gcloud/application_default_credentials.json:ro -e GOOGLE_CLOUD_PROJECT=agentic-librarian-prod -e PYTHONPATH=/app/src -e PYTHONIOENCODING=utf-8 -e DATABASE_URL='"$PROD_DB_URL"' -e HARDCOVER_API_KEY -e GOOGLE_BOOKS_API_KEY -e OPEN_LIBRARY_CONTACT agentic_librarian-app:latest'
B=gs://agentic-librarian-prod-style-reports
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
CHECKPOINT=data/reports/work-rebuild-answers.jsonl
```

Never echo `PROD_DB_URL` or a key. **Google Books prints its request URL, which carries its
key, when a request fails** (ADR-107's residual): do not paste the dry run's output anywhere
shared. Reports may be local paths under `data/reports/` (git-ignored) or `gs://` objects and
are never overwritten. The checkpoint is always a local file under the mounted checkout.

**The works file** names one work id a line; put the title after a `#` so the file reads:

```text
# GH #230: works whose details came from another book (2026-12-25)
00000000-0000-0000-0000-000000000000  # Whirlwind
```

A line names no author: the work is scouted under its Author credits as stored. If a credit
is wrong, correct it with the author-credit repair (`author-credit-repair-203.md`) first.

The one flag a line may carry is `accept-other-edition`, for a work that really IS the
adaptation, the comic or the illustrated edition the check would take the record for (a
comics genre on the fresh record always triggers the check, so a real comic needs it):

```text
00000000-0000-0000-0000-000000000000 accept-other-edition  # the graphic novel, as the reader logged it
```

It is recorded in the report's hashed inputs (`inputs.accept_other_edition`) and the work's
section says `accepted_as_other_edition: true`. At
most 100 works a report. Keep the file beside the reports (`$B/work-rebuild/works-$STAMP.txt`
or `data/reports/`); it holds work ids and titles only.

## 0. Before you start

- **Hardcover must be answering.** A dry run with a dead key shows `a source failed for 3
  works in a row` within seconds and plans nothing (`source_failed`); with no key at all it
  refuses before asking (`HARDCOVER_API_KEY is not set`). Check the alert
  `hardcover-key-refused` and `monitoring-alerts.md` first. After a work with a failed
  request the run waits 31 seconds (Open Library pauses itself for 30 after a failure).
- **The author-credit repair has been applied** for these works: the credits the tool scouts
  under are the ones stored now.
- **Take an on-demand backup before the APPLY** and note its ID (`rollback.md` section 5):
  `gcloud sql backups create --instance=librarian-sql --description="pre work rebuild (#230)"`.
- Pick a quiet moment for the apply. Do not run a works merge, a style re-scout apply or an
  author-credit repair apply at the same time (this apply refuses while a style re-scout
  apply holds its lock; the others would make one of the two roll back).

## 1. Rehearsal on a throwaway local copy (first; no prod write)

On a copy of a catalog snapshot taken after the author-credit repair (the eval suite's
snapshot is one: `key_facts.md`, "Running the eval suite"; a new `db snapshot` reads prod and
needs the owner's go-ahead). Never against a database a reader's data is used from, and never
against the local development database.

```bash
docker exec agentic_librarian_db sh -c 'createdb -U "$POSTGRES_USER" -T eval_base_<date> rebuild_rehearsal'
export DATABASE_URL=postgresql://<local user>@localhost:5432/rebuild_rehearsal
uv run python scripts/rebuild_work_details.py --works data/reports/works-$STAMP.txt \
    --checkpoint "$CHECKPOINT" --report data/reports/rebuild-rehearsal-$STAMP.json
uv run python scripts/rebuild_work_details.py --apply \
    --report data/reports/rebuild-rehearsal-$STAMP.json --expect-report-sha256 <the SHA-256 it printed>
# step 5's verify snippet, against the copy
uv run python scripts/rebuild_work_details.py --works data/reports/works-$STAMP.txt \
    --checkpoint "$CHECKPOINT" --report data/reports/rebuild-rehearsal-again-$STAMP.json
docker exec agentic_librarian_db sh -c 'dropdb -U "$POSTGRES_USER" rebuild_rehearsal'
REHEARSAL_DB="$(head -1 "$CHECKPOINT" | python -c 'import json,sys; print(json.load(sys.stdin)["database"])')"
```

Expect: the first dry run prints `Asking about N works (0 answers kept ...)` and the requests
it made; the apply prints `APPLIED:` with `works_rebuilt` equal to the report's
`summary.by_class.rebuild`; the second dry run prints `Asking about 0 works (N answers kept
...)`, makes no request, and classes every rebuilt work `already_matches`. Do not run the
queue step against the copy: there is no queue for it (with the four queue settings unset it
refuses, `the queue is not configured`). Drop the copy and, if the snapshot's template was
made for this, the template too (`series-links-backfill.md` §1 says why).

### As it was run on 2026-12-26

On a Windows host, local Postgres in the compose container, from the main checkout's own venv,
as `series-links-backfill.md` §1 was run:
- The template: `db snapshot --dry-run`, `db snapshot --yes`, `db restore --snapshot 20261226`
  (the eval suite, `key_facts.md`). The dry run listed the same 22 catalog tables as every
  snapshot, no reader table. The copy:
  `docker exec agentic_librarian_db sh -c 'createdb -U "$POSTGRES_USER" -T eval_base_20261226 rebuild_rehearsal'`.
- No `DATABASE_URL` was typed. The tool was started as
  `DATABASE_URL= POSTGRES_HOST=localhost POSTGRES_PORT=5432 POSTGRES_DB=rebuild_rehearsal .venv/Scripts/python scripts/rebuild_work_details.py ...`,
  so the user, the password and the Hardcover and Google Books keys came from the checkout's
  `.env`, which the tool loads. The URL in the block above carries no password; it was not tried.
- **The dry run prints its database only at the end, after its requests.** Check where it
  resolves before the first run, with the same environment:
  `python -c "from agentic_librarian.db.session import DatabaseManager; from agentic_librarian.etl.work_rebuild import database_label; print(database_label(DatabaseManager().engine))"`
  (it printed `localhost:5432/rebuild_rehearsal`). The apply prints `Database:` before it writes.
- The works file was written from a read-only query on the copy (title, plus the author for
  "Relentless", which has a second work by another author), after checking each work's Author
  credits against the list.

Printed, against what this section says to expect:
- Dry run: `Asking about 17 works (0 answers kept ...)`, `Hardcover requests at most 84, one every
  3.0 s.`, one progress line a work, then the summary: `rebuild: 10`, `thin_record: 4`,
  `possible_other_edition: 1`, `already_matches: 1`, `not_found: 1`; 85 trope links, 38 work and 1
  edition style tag links, 10 work and 1 edition scout records, 10 editions and 2 narrator
  links to delete; 2 works with a field cleared (moods); no `PROBABLY THE SAME BOOK`. The
  console also shows the Hardcover scout's own `took an edition with no language, as a
  fallback` lines (on stderr, so they can print above the first line); they are not errors.
- Apply: `Database: localhost:5432/rebuild_rehearsal`, `APPLIED:` with `works_rebuilt: 10`
  (equal to `summary.by_class.rebuild`), `trope_links_deleted: 85`, `work_style_rows_deleted: 48`,
  `editions_cleared: 10`, `narrator_links_deleted: 2`, `edition_style_rows_deleted: 2`,
  `author_profiles_recomputed: 12`; about 20 seconds including start-up.
- Verify: section 5's snippet passed as written for all 10 (year and tags equal to
  `details.*.new`, `deep_pass_due` true, no trope link, no style row, every edition kept with
  every detail empty and no narrator). The description was also compared, by hash, with
  `details.description.new`: equal for all 10. The 7 works left alone were unchanged in every
  column checked. Row counts of every table, before and after: only `work_tropes` (−85),
  `work_style_tags` (−38), `edition_style_tags` (−1), `style_scout_records` (−11),
  `edition_narrators` (−2) and `author_style_tags` (+14) changed. The last is the recompute of
  the 12 authors' blended profiles (expected; it can go up or down: here two authors gained 7
  tags each). The snippet does not count edition style tag links: count them as well.
- Second dry run: `Asking about 0 works (17 answers kept ...)`, no request, the checkpoint's
  bytes unchanged, the 10 rebuilt works `already_matches` (11 with the one that already
  matched), nothing planned. Its report-only lists are empty (`contributor_differences` 3 → 0,
  `series_links_kept` 6 → 0): they are built only for planned works, so read them in the report
  that is applied.
- Dropped: `rebuild_rehearsal` and `eval_base_20261226` (the eval suite uses the newest
  template, and a new one has no eval readers). The snapshot files stay under
  `~/.shelfwright-eval/snapshots/20261226/`; `db restore` without `--snapshot` would now pick it.

For the prod dry run from the WSL clone, the checkpoint is the file written here
(`data/reports/work-rebuild-answers.jsonl` in the checkout the rehearsal ran from): copy it into
the checkout that is mounted, or mount that checkout, and its first line names
`localhost:5432/rebuild_rehearsal` for `--accept-checkpoint-database`.

The rehearsal's answers are real requests on the same key and are not wasted: the copy holds
the same works under the same ids, so the prod dry run reuses them with
`--accept-checkpoint-database "$REHEARSAL_DB"`. An answer is used only for a work with the
same id, title and Author credits. Without a rehearsal, leave that flag out.

**Answers from before the Hardcover same-title fix (PR #331) are asked again.** Each kept
answer carries the version of the Hardcover lookup that gave it
(`HARDCOVER_LOOKUP_VERSION`, now 2); the file still opens with an answer that lacks it or
carries another one, but that answer is neither reused nor planned from: a run that stops
before asking such a work again leaves it out of its report. The tool keeps one answer per
work for all three sources, so such a work is asked again whole, although only the Hardcover
lookup changed. For the 2026-12-26 rehearsal checkpoint that is all 17 works once: about 17 x
3 Hardcover requests (two searches and the book, more for works asked under several
credits), 17 Google Books and about 34 Open Library requests, about 3 minutes at the default
3 seconds per Hardcover request. The dry run prints how many answers it asked again for this
reason (`asked again because they predate the current Hardcover lookup`).

## 2. Dry run on prod (read-only)

```bash
$RUN python scripts/rebuild_work_details.py --works "$B/work-rebuild/works-$STAMP.txt" \
    --checkpoint "$CHECKPOINT" ${REHEARSAL_DB:+--accept-checkpoint-database "$REHEARSAL_DB"} \
    --report "$B/work-rebuild/plans/plan-$STAMP.json"
```

It reads the named works in a read-only transaction and closes it, asks the sources with no
transaction open, reads the works again and plans from that. It refuses before asking
anything when a named id is not in the catalog. It prints the counts per class, what the
apply would delete, the requests it made, the report's location and its SHA-256. A run that
stopped early (`STOPPED EARLY: ...`) kept every answer it had: run the same command again
with a new `--report` path.

## 3. Read the report

For each work, in `works[]`:

- **`class` and `reason`.** Only `rebuild` changes anything.
- **`details`**: `now` and `new` side by side for year, genres, moods and description, and
  `cleared` (fields the fresh record does not have, which the apply clears). **This is the
  check that matters**: the `new` column must describe the book the reader meant. If it
  describes yet another book, take the work out of the works file and plan again. The dry
  run also prints `Planned works with a field cleared: N` and lists each with the fields.
- **`probably_same_book`**: true when the stored year equals the fresh one and at least 80%
  of the shorter description's distinct words are in the other (one blurb with a sentence
  added or removed). Such a work is still planned, and its tropes and style would be deleted
  and bought again for a book that was already right. The dry run prints these on their own
  (`PROBABLY THE SAME BOOK`), and `report_only.probably_same_book` lists them: drop their
  lines unless the tropes are known to be the other book's. The test misses one book
  described in other words, and can join two blurbs that share stock phrases.
- **`thin_because`** (class `thin_record`): which condition failed. Such a work is left
  alone; if the fresh record is still right, it needs a richer source, not this tool. When
  Hardcover is not behind the credit, `Hardcover's own record has no real description` is
  listed too, even when Hardcover answered with a full record of another book: read `sources`
  for what it answered. In the rehearsal, run before the same-title fix (PR #331), that was
  the usual cause: for "Instinct", "Relentless" and "Whirlwind" Hardcover's search answered
  with the other same-titled book (the one whose details the work holds, or its sequel), and
  the guard refused it. Since the fix the lookup finds the asked author's book, with one
  limit: Hardcover can hold a second, bare record of the same book by the same author,
  titled exactly as asked; when its search entry carries ISBNs the lookup cannot tell it
  from a new release and picks it over the fuller, subtitled record ("Whirlwind" by John
  Ferling). Check a thin record for that before ruling on it.
- **`twins`** / **`pending_merge_with`** (classes `twin`, `pending_merge`): run the works
  merge (`works-merge.md`) on the pair first, then plan again.
- **`chosen_credit`, `sources_behind_it`, `sources`**: which credit it was found under, which
  sources stand behind it, and for every source and credit what it answered and why it was or
  was not accepted (the guard's reason, or `the guard accepts it, but the record lists no
  contributor ...`).
- **`contributors`**: stored, by role, beside the fresh record's. The apply does not change
  them (`changed_by_the_apply: false`).
- **`editions`**: what each edition holds now. All of it is cleared and refilled by the fill,
  except an edition with no format, which no fill can refill: it is left as it is and listed
  in `editions_not_cleared`.
- **`deleted`** and **`kept`**: counts. `kept.reading_history` and the others must be what
  you expect the work to have.

And in `report_only`:

- **`contributor_differences`**: stored links the fresh record does not list (each with its
  `remove_line` for the author-credit repair's `--remove-links` file) and the record's
  contributors the work lacks. Nothing here is applied; a link judged wrong goes through
  `author-credit-repair-203.md`.
- **`series_links_kept`**: rebuilt works with a series link. The link is kept; if it is the
  other book's series, correct it with `series-links-backfill.md` §7.

`summary.run.requests` is what the run asked; `archive` is what the apply would delete, in
full.

## 4. Apply (the owner's go-ahead for this report; backup first)

```bash
$RUN python scripts/rebuild_work_details.py --apply \
    --report "$B/work-rebuild/plans/plan-$STAMP.json" --expect-report-sha256 <the SHA-256>
```

One transaction: the tool's advisory lock (namespace 230), a refusal if a style re-scout
apply is running, `work_contributors`, `work_tropes`, `editions` and `edition_narrators`
locked against writers (a deep pass, a fill, a new edition or a merge waits; at most 10
seconds before the apply gives up), the named works' rows locked, and every rebuilt work's
and edition's style lock. Then it re-plans from the report's recorded answers against the
database as it is, and applies only if the operations equal the reviewed ones in both
directions. It prints the count of each thing it wrote and each rebuilt work.

It refuses (`REFUSED: the database has drifted from the report ...`, nothing changed) when
anything the report reviewed changed since the dry run: a field of a work, a contributor
link, an edition added or changed, a trope or narrator linked, a style re-scout, a deep pass
that ran, a work deleted, or a named work whose class changed. Run step 2 again; with the
same checkpoint it asks nothing for works that did not change.

It also checks that **what you read is what it applies**: it renders the report's sections
(every work's section, the report-only lists, the summary and the archive) from its own plan
and refuses (`the report's sections differ from what was reviewed ...`) unless the file holds
exactly them. So an edited `details.new`, a changed count, or a recorded answer edited with its
hash and tokens recomputed, is refused. So is a report the database has moved away from in
something it shows but the apply does not write; the usual causes are a logged read, a new
suggestion (the Librarian writes these), a To Read row or an import row (`kept` counts), a
series link, a left-alone work's details, a new `detected_duplicates` row, or a style
vocabulary tag renamed (it is named in the archive). The refusal names the work and the field
path that differ (the first five, and how many more). Run the dry run again: with the same
checkpoint it makes no request. The limit: the recorded answers are the
trusted input, and the SHA-256 the dry run printed pins them. A report edited consistently
throughout is a different report, which only that pin refuses: always pass
`--expect-report-sha256` with the value printed by the dry run you reviewed.

It also refuses a report whose bytes are not the approved SHA-256, or one made against another
database (`--accept-report-database '<its database>'` when that is this database under
another address).

## 5. Verify (read-only)

```bash
WORKS='<id1>,<id2>'     # the rebuilt work ids, comma-separated
$RUN python -c '
import os, sys
from sqlalchemy import create_engine, text
from agentic_librarian.db.session import resolve_database_url
ids = sys.argv[1].split(",")
c = create_engine(resolve_database_url()).connect()
q = lambda sql: c.execute(text(sql), {"ids": ids}).all()
print("works:", q("SELECT id, title, original_publication_year, genres, moods, deep_enriched_at IS NULL AS deep_pass_due FROM works WHERE id::text = ANY(:ids)"))
print("trope links (expect none):", q("SELECT work_id, count(*) FROM work_tropes WHERE work_id::text = ANY(:ids) GROUP BY 1"))
print("editions (expect every detail empty):", q("SELECT e.work_id, e.id, e.format, e.isbn_13, e.page_count, e.audio_minutes, e.publication_date, (SELECT count(*) FROM edition_narrators n WHERE n.edition_id = e.id) FROM editions e WHERE e.work_id::text = ANY(:ids) ORDER BY 1, 3"))
print("style rows (expect none):", q("SELECT (SELECT count(*) FROM work_style_tags WHERE work_id::text = ANY(:ids)), (SELECT count(*) FROM style_scout_records r JOIN editions e ON e.id = r.edition_id WHERE e.work_id::text = ANY(:ids)), (SELECT count(*) FROM style_scout_records WHERE work_id::text = ANY(:ids))"))
print("kept:", q("SELECT w.id, (SELECT count(*) FROM reading_history h JOIN editions e ON e.id = h.edition_id WHERE e.work_id = w.id), (SELECT count(*) FROM to_read t WHERE t.work_id = w.id), (SELECT count(*) FROM suggestions s WHERE s.work_id = w.id), (SELECT count(*) FROM import_rows i WHERE i.work_id = w.id), (SELECT count(*) FROM work_series ws WHERE ws.work_id = w.id) FROM works w WHERE w.id::text = ANY(:ids)"))
c.close()' "$WORKS"
```

Pass: each work's year and tags are the report's `details.*.new`; `deep_pass_due` is true;
no trope link and no style row; every edition is still there with every detail empty and no
narrator; the `kept` counts equal the report's `kept` (reading history, To Read,
suggestions, import rows, series links). Not run by the author.

## 6. Queue the fills, then the deep passes (owner's go-ahead)

The apply made each work eligible for the deep pass (`deep_enriched_at` is NULL) and each
edition for the fill (no ISBN, page count or length), but nothing queues them by itself. The
app queues a deep pass only for a work it has just created, and a fill only for an edition a
reader has just created. The existing sweeps would pick these up, but they sweep the whole
catalog: `clean_catalog.py --requeue-unenriched` queues every unenriched work at once, with no
report and no pacing, and the edition sweep plans only editions a reader chose. So this tool
queues exactly what its apply cleared.

Read the four queue settings from the live service (`edition-fill-sweep-304.md` §3 has the
`gcloud run services describe` snippet and the credentials the Cloud Tasks client needs), export
them, then:

```bash
docker run --rm -v "$PWD":/app -w /app --add-host=host.docker.internal:host-gateway \
  -v "$ADC:/home/appuser/.config/gcloud/application_default_credentials.json:ro" \
  -e GOOGLE_CLOUD_PROJECT=agentic-librarian-prod -e PYTHONPATH=/app/src \
  -e DATABASE_URL="$PROD_DB_URL" \
  -e CLOUD_TASKS_QUEUE="$CLOUD_TASKS_QUEUE" -e ENRICH_TARGET_BASE_URL="$ENRICH_TARGET_BASE_URL" \
  -e ENRICH_INVOKER_SA="$ENRICH_INVOKER_SA" -e ENRICH_OIDC_AUDIENCE="$ENRICH_OIDC_AUDIENCE" \
  agentic_librarian-app:latest \
  python scripts/rebuild_work_details.py --queue \
  --report "$B/work-rebuild/plans/plan-$STAMP.json" --expect-report-sha256 <the same SHA-256>
```

It checks the report against the SHA-256, prints the database and all four settings (**read
them**), reads the rebuilt works and their editions, and queues:

- one edition fill per cleared edition that is still empty on the same work, the first at
  once and then one every 30 s (`--interval-seconds`, at least 10: the edition sweep's pace for
  the shared Hardcover key);
- then one deep pass per rebuilt work with no deep-pass stamp and no real trope link (by the
  shared fallback predicate), the first 600 s after the last fill (`--deep-delay-seconds`, at least
  300), then one every 60 s (`--deep-interval-seconds`).

Fills first on purpose: for an audiobook the fill stores the catalog's narrators, and the
deep pass then adds a model's narrators only to an edition that has none. Each completed deep
pass requests the style scout itself. A work or edition that does not need its task is listed
as `NOT QUEUED` with the reason (a deep-pass stamp, real trope links, an edition that has
details again, moved, or has no format). A work whose details are no longer the ones the
report wrote (an import's persist can change them) gets a `NOTE:` line and still gets its
tasks: it needs its tropes either way. Just before each work's deep pass is queued, it looks
for twins and `detected_duplicates` rows again (the dry run's check) and skips the deep pass,
with the reason, when it finds one; a rebuilt work that no longer exists is skipped too.
"Still empty" for a fill means no ISBN, page count or length: an edition refilled with only a
date or only narrators counts as empty and a second run queues its fill again. **Run it only
after the apply:** before it, a work with no deep-pass stamp and no real trope, or an edition
that is already empty, would get its task all the same. It prints each task with the time it runs and the last time. **Do not run it
again before that last time plus about 15 minutes**: each task would be queued twice. A
failed enqueue stops the run (`STOPPED at work ...`); the task it stopped at may or may not be
queued; check the queue before running it again (`gcloud tasks list --queue=librarian-enrich
--location=us-central1`).

**The backstops, if this step is not used.** Each sweeps more than these works, so read its
dry run before applying:

```bash
$RUN python scripts/clean_catalog.py --requeue-unenriched --dry-run     # lists every unenriched work
$RUN python scripts/requeue_edition_fills.py --report "data/reports/edition-fill-304-$STAMP.json"   # reader-chosen editions only
```

## 7. After the deep passes

When the last task's time has passed, run step 5's snippet again: each work should have trope
links and `deep_pass_due` false, and its editions their details back. Then:

- **A deep pass that found nothing** answers 503 and is delivered again, up to eight times at
  the queue's backoff (hours), then given up (`empty_deep_pass_gave_up` in the service log).
  The work has `deep_enriched_at` set and no trope: `clean_catalog.py --requeue-unenriched`
  lists it as `no_real_trope`. Queue it again only after looking at why (a title the trope
  model cannot place stays empty however often it is asked).
- **A deep pass over the daily budget** is deferred to the next UTC day (`deferred`).
- **A fill that Hardcover did not answer** is delivered again for about five minutes and then
  given up (`hardcover-fill-gave-up` alert); the edition stays empty and step 6 queues it
  again on its next run (or the edition sweep, for a reader-chosen edition).

Until a work's deep pass has run, a reader's profile and the Librarian's picks see it without
tropes (ADR-109's residual).

## Residuals (what this tool does not make right)

- Pitches keep their words: `suggestions.justification` and `because_tropes` were written
  about the other book and are not touched.
- The deep pass derives tropes from the title and author only, not from the fresh
  description.
- A style scout already running when the apply commits may have read the old details and
  store after it; that subject then has a record again, and the style scout the deep pass
  requests skips it. Check `style_scout_records.scouted_at` for the rebuilt works after the
  queue step; the re-scout tool (`style-rescout.md`) can redo one.
- The queue settings' audience is printed but not checked against the service's (GH #313).
- A Google Books reply with HTTP 200 whose body is not JSON reads as "no record" (the record
  is then thinner; with Hardcover required for a rebuild it cannot make one on its own).
- The twin test is the deep pass's write's (exact title, exact name); the fast pass's looser
  lookup (`find_existing_work`) can match works this test does not. A twin created between
  the queue step and a work's deep pass (up to about 45 minutes) is not seen.
- Underneath the pacer, the scouts' HTTP session resends a request Hardcover answers 429 or
  5xx up to three more times within about 6 seconds: a rate-limited reply can send up to four
  Hardcover requests in a burst.
- "Probably the same book" flags easily when the descriptions are very short (a few shared
  words are most of them).
- The other-edition check cannot see an abridgement or a foreign edition that carries the
  same roles and genres as the novel.

## Undo

The apply OVERWRITES four fields and the deep-pass stamp of each rebuilt work and the details
of each edition, and DELETES trope links, narrator links and style rows. The report's
`archive` holds every one of them as it was:

- `works`: year, description, genres, moods and `deep_enriched_at` before the apply;
- `trope_links`: work, trope, score and justification (the trope rows were not deleted);
- `editions`: ISBN, page count, length and date before; `narrator_links`: edition and
  narrator (the narrator rows were not deleted);
- `work_style_tags`, `edition_style_tags`, `work_scout_records`, `edition_scout_records`: the
  rows in full.

Putting a work back is a hand-written, reviewed statement from those rows, on the owner's
go-ahead; no tool does it. Style rows are written only through `style_vocab/service.py`, so
restoring them by hand bypasses its rules: prefer letting the style scout re-scout the work.
What the fills and deep passes wrote after the queue step is not in the archive (see
`edition-fill-sweep-304.md`, Rollback). Restoring the backup from step 0 undoes everything
since, including what readers did. Not run by the author.

## Not in this tool

Finding which works are affected (GH #230's audit); changing contributors (the author-credit
repair); correcting series links (the series links backfill); works named by a sweep rather
than by an operator.
