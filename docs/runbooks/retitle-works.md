# Runbook: take the series out of the stored titles (GH #300, ADR-129)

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
old form is no name of the book; a book known under two names stays as it is (see issue 373, a book found under
either of two titles). "Mistborn", which is *The Final Empire*, stays for that reason.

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
