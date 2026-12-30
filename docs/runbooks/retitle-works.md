# Runbook: take the series out of the stored titles (GH #300, ADR-129), and give a book another title (GH #373, ADR-136)

"Fourth Wing (The Empyrean, #1)" becomes "Fourth Wing". The series is stored as data (ADR-104) and stands under the
author on every screen (ADR-125), so the reader sees no difference.

Operator-run. It writes `works.title` in prod and nothing else. The owner reads the whole list and approves the
report by its SHA-256 before any apply.

- Tool: `scripts/retitle_works.py`. Rules, gate and limits: `src/agentic_librarian/etl/retitle.py`.
- It needs `DATABASE_URL` and nothing else: no Gemini key and no `.env` (a test runs it so). It asks no source and no
  model, costs nothing, and takes seconds.
- No migration.

> **NOT REHEARSED on a database that was written to.** The dry run was run on 2026-12-29 on a local copy of the
> catalog, read-only: 1,178 works, 278 `drop_label`, 22 `trim`, 8 left alone. The apply and the undo run in CI
> against Postgres (`test/integration/test_retitle_db.py`), the way section 3 and 5 do it. Neither has been run by
> hand. The commands of section 1 are the ones of the other prod data tools; as written here they have not been run.
> An independent review played the apply, the undo and the drift refusals on a copy of the catalog (2026-12-29).

## What it does

| Kind | What changes | When |
|---|---|---|
| `drop_label` | The label goes, and spaces too many with it. | The book is linked to every series the label names, at that number: the screen's own rule. |
| `trim` | Only spaces go. | A space at either end, or two in a row. |
| `set_title` | The title you wrote. | The book has a line in the corrections file. The other two kinds then leave it alone. |

A zero-width space or a byte-order mark goes from every title the tool changes, and from every new book (two stored
titles hold one); the table shows it as ¤, as it shows a space that goes as ␣.

Left alone, each with its reason: a label that no link says, or says otherwise; a title another work of one of its
contributors has; a title that would name volume 1 ("Saga (Saga, #2)"); a change that would take a "Because you
loved ..." line off a reader's card.

## The order

1. **Deploy the code first.** Before it, the lookup and the tools go by the label in a stored title:
   - an import of "Omnibus (S, #4-6)" would be stored under a bare "Omnibus" that is volumes 1 to 3;
   - "more Mistborn, please" would count as asking for "Mistborn: The Final Empire";
   - a deep pass or a works merge would write by the old title;
   - the links backfill would take a book whose label Hardcover disputes for undisputed.
2. **Apply or drop every report of another tool that waits.** Reports of the links backfill, the works merge, the
   narrator repair and the work rebuild hold titles, and refuse after this one.
3. **Run the works merge first if it lists pairs.** Two copies of one book keep their titles here (`title_taken`).
4. **`CHAT_SERIES_ORDER` stays on** (on in production since 2026-12-29). The chat's own tools give the model the
   stored title, which for about one book in four says the volume today ("Iron Flame (The Empyrean, #2)") and will not
   any more. With the switch on, code refuses a later volume whatever the model knows (ADR-118). Do not apply while it
   is off.
5. Dry run, the owner's reading, apply.

## 1. Set up

As the other prod data tools (`series-links-backfill.md`, "Where it runs"): a WSL shell at `~/agentic_librarian` with
the Cloud SQL proxy running and `PROD_DB_URL` set, from a checkout that holds the tool.

```bash
ADC="$HOME/.config/gcloud/application_default_credentials.json"
RUN='docker run --rm -v '"$PWD"':/app -w /app --add-host=host.docker.internal:host-gateway -v '"$ADC"':/home/appuser/.config/gcloud/application_default_credentials.json:ro -e GOOGLE_CLOUD_PROJECT=agentic-librarian-prod -e PYTHONPATH=/app/src -e PYTHONIOENCODING=utf-8 -e DATABASE_URL='"$PROD_DB_URL"' agentic_librarian-app:latest'
R=gs://agentic-librarian-prod-style-reports/retitle/$(date -u +%Y%m%dT%H%M%SZ).json
```

Never echo `PROD_DB_URL`.

**Titles by hand**, if there are any: a text file with one line a book, and why. Keep it; pass it to every dry run.

```
title <work id> <the new title>  # why
```

A "#" with a space on both sides begins the reason, so "C# in Depth" is a title. A line that is in force plans nothing.
The dry run lists the candidates: every title in "left alone" has its work id.

**A title set by hand to another name is no longer found under the old one.** The lookup takes two titles for one
book when they differ by a series label, a kind of book, an article or punctuation, and by nothing else. So the next
import or chat request for the old name, by the same author, stores the book a second time. Only set a title whose
old form is no name of the book; a book known under two names keeps its title and gets the other one as an
alternative title (section 6, GH #373). "Mistborn", which is *The Final Empire*, stays for that reason.

Known on 2026-12-29, ten. Played on the local copy (2026-12-29, the old titles looked up after the change): the first
eight are still found under their old title; the two of Lacey Lehotzky are not, and a re-import under the old title
stores a new work. The owner decided to rename those two all the same. If that happens, the works merge joins the pair
(until issue 373); an undo leaves such a row and lists it (`NOT GIVEN BACK`).

| Stored | Linked as | By hand |
|---|---|---|
| A Touch of Darkness (Hades & Persephone, #1) | Hades x Persephone Saga #1 | A Touch of Darkness |
| Archer's Voice (Pelion Lake, #1) | Where Love Meets Destiny #1 | Archer's Voice |
| Beneath (Conform, #0) | Conform #0.5 | Beneath |
| Conform (Reform, #1) | Conform #1 | Conform |
| Don't Let the Forest In (Don't Let The Forest In, #1) | no series: ruled "not a series" | Don't Let the Forest In |
| Maybe Someday (Maybe, #1), Maybe Not (Maybe, #1.5), Maybe Now (Maybe, #2) | Maybe Someday, same numbers | the title alone |
| And So The Breaking Begins: Mindbreaker Duet, Book 1 (An Age of War and Prophecy 3) | An Age of War and Prophecy #3, Mindbreaker Duet #1 (in production since 2026-12-29) | And So the Breaking Begins |
| And So The Storm Screams: Mindbreaker Duet book 2 (An Age of War and Prophecy 4) | An Age of War and Prophecy #4, Mindbreaker Duet #2 | And So the Storm Screams |

The two last ones carry their series in a form the label reader does not read, so the rule cannot shorten them.

## 2. Dry run

```bash
$RUN python scripts/retitle_works.py --report "$R" [--corrections <file>]
```

It reads in one read-only transaction and writes two files: the report, and beside it the same as a table to read
(`.md` for `.json`). It prints every change, every title left alone, and:

- `Works one title would name`: perhaps one book twice. For the works merge, not for this tool.
- `'Because you loved ...' lines: N shown before, N after, 0 lost`. The two numbers must be equal. A change that would
  cost a line is already left alone (`a_card_would_lose_its_line`).
- `Corrections file: ... NOT planned`: a line of yours that something speaks against. It must be 0, or you know why.

**The owner reads the table, all of it.** What to look for: a "Title then" that is not the book's name; a line where the
series in the label and the one beside it are not the same series.

## 3. Apply

With the owner's go-ahead for this report's SHA-256.

- Take a backup and note its id (`rollback.md` section 5).
- Let the enrichment queue run empty, and start no import. A deep pass that began with a title set by hand would come
  back with the old one and store the book a second time. (The other two kinds are safe: the old title finds the work.)

```bash
$RUN python scripts/retitle_works.py --apply --report "$R" --expect-report-sha256 <the SHA-256>
```

One transaction. It takes its own lock and the links backfill's, keeps writers off `authors`, `works`,
`work_contributors`, `series` and `work_series` while it plans again, and refuses unless the plan is the reviewed one:
any title, credit, link or competing work that changed, and any new book that needs a change. Then it writes, reads
back, and counts the cards' lines again. Expect `APPLIED, and read back as written` with the numbers of the dry run.

`REFUSED: the database has drifted` names what moved. Nothing was changed: make a new dry run, and read what is new.

## 4. Check

- The same dry run again, with a new report name: `Changes: 0`, and the same titles left alone.
- In the app: a book's row in History, a search for "Empyrean #1", a To Read card with a "Because you loved" line.
- `$RUN python scripts/clean_catalog.py --merge-works`: no new applyable cluster, no new lookup pair and no new
  conflict. The report-only fuzzy list may grow: bare titles share more of their words with each other than titles with
  their series in them did (on the local copy it went from 91 to 97 clusters). That list is never applied.

After it:

- **Eval.** The next catalog snapshot has the new titles. The personas find their books by title and author, under
  either spelling. A title set by hand is found only under its new one: check that no persona names the old one.
- **Links backfill.** The kept answers (`--checkpoint`) stay valid. A dry run plans what it planned before.

## 5. Undo

```bash
$RUN python scripts/retitle_works.py --undo --report "$R" --expect-report-sha256 <the SHA-256>
```

Gives every title of the report back that is still the one the apply wrote, and lists the others. It does not give
back a title that another work of the book's contributors has by now (a request for the old name of a book renamed by
hand stores a second work): it prints `NOT GIVEN BACK` with both work ids, and the pair is for the works merge. The code
works with either kind of title, so an undo needs no redeploy. Books added since keep the title they were stored with.

## 6. Also titled: a book found under another title as well (GH #373, ADR-136)

"Mistborn" keeps the title it shows and is found under *The Final Empire* and *Mistborn: The Final Empire* as well. The
catalog lookup compares an alternative title exactly like the stored one (fold, series label, ": A Novel"), never by a
rule of its own; a request with a label for another volume is still another book. Only the owner adds one, by this
list. It writes rows of `work_alternative_titles` and nothing else (and whatever else the same report plans, see
step 3).

> **NOT REHEARSED on a database that was written to.** The round trip (dry run, apply, drift refusals, undo, the
> request making a second work again after the undo) and the schema before the migration run in CI against Postgres
> (`test/integration/test_alternative_titles_db.py`). None of it has been run by hand.

### The order

1. **The migration runs on production first** (`b4c5d6e7f8a9`, one new table; ADR-058: back up, migrate, merge,
   deploy). As in `easy-rating-rollout.md` A1 to A3: a backup, `alembic upgrade head` from a checkout of the branch,
   then `SELECT version_num FROM alembic_version` reads `b4c5d6e7f8a9` and `SELECT count(*) FROM work_alternative_titles`
   reads 0. It takes a moment's lock on `works` and waits at most five seconds; on `lock timeout` nothing changed, run
   it again. The startup guard refuses the new code on a database without it.
   - **The code is safe before it**: every reader asks whether the table exists, and without it the lookup and this
     tool's other operations answer as before. Only "also" lines refuse (`migration b4c5d6e7f8a9 is not applied`).
   - Rollback of the table: `alembic downgrade a3b4c5d6e7f8` drops it and every alternative title with it; requests
     under them make second works again. The applied reports are the record to apply them from again.
2. Merge, deploy.
3. **The list, its dry run, the owner's reading.** A file, kept, one line a title:

   ```
   also <work id> <the other title>  # why
   ```

   For Mistborn (its work id from the dry run's table, or a read-only query):

   ```
   also <Mistborn's work id> The Final Empire  # its title in the US and in most editions
   also <Mistborn's work id> Mistborn: The Final Empire  # the title of the reissues
   ```

   ```bash
   $RUN python scripts/retitle_works.py --report "$R" --corrections <the file>
   ```

   The table to read has a section **"Also found under"**: the title each book keeps, the other title, the author,
   your reason, and a "Look at" column (`also the name of its series ...`). A refused line is in "Left alone" with its
   reason and `ASKED FOR BY HAND`. **The report lists every change the tool plans, of every kind**: if titles still
   carry labels that may go, they are in "Changes" too, and the apply makes them. Read them, or apply their report
   first (sections 2 and 3).
   - `Corrections file: N lines, 0 already in force, 0 NOT planned`: anything else, read "Left alone".
4. **Back up, let the enrichment queue run empty and start no import, then apply** with the owner's go-ahead for
   this report's SHA-256. The same as for every apply of this tool (section 3): while it plans it holds `authors`,
   `works`, `work_contributors`, `series` and `work_series` against every writer, so a book being added or a deep pass
   waits on it, and a report may carry label or title changes as well. For the "also" lines themselves, the apply
   also takes the creation lock of each title for each credited name before it plans again, so a book being added
   under that title waits for it, or it for the book, and is not stored twice.

   ```bash
   $RUN python scripts/retitle_works.py --apply --report "$R" --expect-report-sha256 <the SHA-256>
   ```

   Each row records the report's SHA-256 and location.
5. **Read back.** The same dry run with a new report name: `Changes: 0`, `2 already in force`. Read-only:
   `SELECT w.title, a.title, a.source, a.report_sha256 FROM work_alternative_titles a JOIN works w ON w.id = a.work_id`.
   In the app, ask the chat whether *The Final Empire* is in the catalog: it names "Mistborn". The Cloud Run logs show
   one `alternative_title_match` line per such match (`jsonPayload.message="alternative_title_match"`, the work id and
   the title asked).
6. **Undo**, if a title was wrong:

   ```bash
   $RUN python scripts/retitle_works.py --undo --report "$R" --expect-report-sha256 <the SHA-256>
   ```

   It removes exactly the rows that report added, found by work, title as written and the report's SHA-256, and lists
   any that no row of that report holds any more (`not removed`: removed already, or the work gone; a row with the same
   title added by another report is that report's and stays), and gives back what else the report changed (section 5). **It does not move books
   back**: a read, a To Read entry or a card that a request attached to the work through a wrong title stays there.
   Find them by the `alternative_title_match` lines of the time the title was in force (work id and title asked), and
   repair them as a separate, reviewed operation.

### What a refusal means

| Reason | What it is | What to do |
|---|---|---|
| `title_taken` | Another work of one of the book's contributors already answers to the title, stored or alternative, or would by this list. Perhaps one book stored twice. | The pair is in `possible_duplicates`: merge them (`clean_catalog.py --merge-works`); do not add the title. |
| `part_of_another_title` | The title is a part of another work's title by one of the contributors ("The Well of Ascension" beside "Mistborn: The Well of Ascension"), or that work's title is a part of it. Requests for that work would find this one. | It names the other book. Leave it; if the two are one book, merge them first. |
| `a_set_box_or_part` | A word of a set, box, part or adaptation the book's title has not: "Boxed Set", "Graphic Novel", "Part One", "1 of 3", "Trilogy", "Duology", "Quartet", "Complete", "Collection", "Collected", "Omnibus", "Anthology", "Saga". | It is another work. Leave it. |
| `carries_a_series_label` | "(Mistborn, #1)". The lookup reads a label against the links itself. | Write the title without the label. |
| `other_numbers` | Digits the stored title has not, or lacks some it has; or a volume in words or roman numerals ("Volume One", "Mistborn II") that its links do not put it at. "Book One of Mistborn" with no place stored and no other work at 1 is planned with a "Look at" flag instead. | Usually another volume or edition. If the book really is known so, say so on the issue first. |
| `another_script` | Letters of a script the book's title has not (a translation). | Translations are other matters, never alternative titles. |
| `already_found_under_it` | The lookup finds the book under it already (its fold, an article, ": A Novel"). | Nothing to add. |
| `names_another_book` | The name of a series the book is a later volume of: requests for volume 1 would find this one. | Leave it. |
| `no_contributor` | Nobody is credited, so nothing can say who else has the title. | Mend the credit first. |
| `REFUSED: ... drifted` | Something the plan reads changed between the dry run and the apply: a work came under the title, a credit, a link, the title itself. | Nothing was changed. A new dry run, a new reading. |
| `REFUSED: ... could not take the locks in time` | A book being added under the title, or another writer, held a lock for ten seconds. | Nothing was changed. Run the same apply again. |
| `REFUSED: ... migration b4c5d6e7f8a9 is not applied` | The table is not there. | Step 1. |
| `clean_catalog.py --merge-works`: `REFUSING the works merge: a work it would delete holds alternative titles` | Until GH #373 slice 3 moves titles to the survivor, the works merge will not delete a work that holds one. Nothing was changed. | Leave the pair, or undo the report that added the titles and merge then. |
| The whole file refused | A work id that does not exist, the same title twice for one work, or a book with both a `title` line and an `also` line. | Mend the file; rename and add a title in two reports. |
