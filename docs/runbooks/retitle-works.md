# Runbook: take the series out of the stored titles (GH #300, ADR-129)

"Fourth Wing (The Empyrean, #1)" becomes "Fourth Wing". The series is stored as data (ADR-104) and stands under the
author on every screen (ADR-125), so the reader sees no difference.

Operator-run. It writes `works.title` in prod and nothing else. The owner reads the whole list and approves the
report by its SHA-256 before any apply.

- Tool: `scripts/retitle_works.py`. Rules, gate and limits: `src/agentic_librarian/etl/retitle.py`.
- It needs `DATABASE_URL` and nothing else. It asks no source and no model, costs nothing, and takes seconds.
- No migration.

> **NOT REHEARSED on a database that was written to.** The dry run was run on 2026-12-29 on a local copy of the
> catalog, read-only: 1,178 works, 278 `drop_label`, 22 `trim`, 8 left alone. The apply and the undo run in CI
> against Postgres (`test/integration/test_retitle_db.py`), the way section 3 and 5 do it. Neither has been run by
> hand. The commands of section 1 are the ones of the other prod data tools; as written here they have not been run.

## What it does

| Kind | What changes | When |
|---|---|---|
| `drop_label` | The label goes, and spaces too many with it. | The book is linked to every series the label names, at that number: the screen's own rule. |
| `trim` | Only spaces go. | A space at either end, or two in a row. |
| `set_title` | The title you wrote. | The book has a line in the corrections file. The other two kinds then leave it alone. |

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
4. **One thing to decide before the apply:** the chat's own tools give the model the stored title. For about one book
   in four it says the volume today ("Iron Flame (The Empyrean, #2)"), and will not any more. With
   `CHAT_SERIES_ORDER` on, code refuses a later volume whatever the model knows (ADR-118). With it off, the model has
   one hint less. Best: switch it on first.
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
The dry run lists the candidates: every title in "left alone" has its work id. Known on 2026-12-29: "Mistborn", which
is *The Final Empire*, and eight labels that do not match their link:

| Stored | Linked as |
|---|---|
| A Touch of Darkness (Hades & Persephone, #1) | Hades x Persephone Saga #1 |
| Archer's Voice (Pelion Lake, #1) | Where Love Meets Destiny #1 |
| Beneath (Conform, #0) | Conform #0.5 |
| Conform (Reform, #1) | Conform #1 |
| Don't Let the Forest In (Don't Let The Forest In, #1) | no series: ruled "not a series" |
| Maybe Someday (Maybe, #1), Maybe Not (Maybe, #1.5), Maybe Now (Maybe, #2) | Maybe Someday, same numbers |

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
- `$RUN python scripts/clean_catalog.py --merge-works`: it lists no pair it did not list before.

After it:

- **Eval.** The next catalog snapshot has the new titles. The personas find their books by title and author, under
  either spelling, except where a title was set by hand: five name "Mistborn" (`book_club_rare_kind`, `book_club_sff`,
  `cradle_midseries`, `sff_omnivore`, `three_to_five`). Change those lines together with the snapshot, not before.
- **Links backfill.** The kept answers (`--checkpoint`) stay valid. A dry run plans what it planned before.

## 5. Undo

```bash
$RUN python scripts/retitle_works.py --undo --report "$R" --expect-report-sha256 <the SHA-256>
```

Gives every title of the report back that is still the one the apply wrote, and lists the others. The code works with
either kind of title, so an undo needs no redeploy. Books added since keep the title they were stored with.
