# Runbook: repair author credits from the wrong record or stored joined (GH #203)

Operator-run, after the PR that adds the tool is merged and deployed. Destructive: the owner
approves the reviewed report before any apply (ADR-082).

- Tool: `scripts/repair_author_credits.py` (logic in
  `src/agentic_librarian/etl/author_credit_repair.py`, name rules in
  `etl/author_credit_names.py`). Also runnable as
  `python -m agentic_librarian.etl.author_credit_repair`.
- Three classes:
  - **Combined credits** ("James Patterson & Candice Fox", "James Patterson, David Ellis",
    "Casualfarmer, CasualFarmer"): split into the real author rows, the works relinked, the
    combined row retired with its style data.
  - **Near-duplicate authors on one work** ("Edward Robertson" / "Edward W. Robertson",
    "Grabrielle Zevin" / "Gabrielle Zevin"): merged onto the better-linked row.
  - **Contributors from another book** (comics creators on *Tomorrow, and Tomorrow, and
    Tomorrow*): no stored fact says where a contributor came from, so the dry run lists
    candidates and **you** name the wrong links in a file. An author left with no work is
    retired.
- What happens to every dependent table: ADR-082 and the module docstring. In short: links
  are repointed, added or deleted as planned; legacy `author_styles` move on a merge and are
  deleted otherwise; style tags and scout records follow the merge rule on a merge and are
  deleted with a combined or orphaned row (never moved to a real author); blended profiles are
  recomputed for every surviving author whose works changed.
- No migration. Every statement names its columns.

**Where it runs:** same as the other prod data tools (`phase6-3-schema-rollout.md` step 1):
a plain WSL shell at `~/agentic_librarian` with the Cloud SQL proxy running and
`PROD_DB_URL` set, docker-wrapped Python, a checkout that contains this tool. Reports may be
local paths or `gs://bucket/object` (the re-scout's reports bucket works; the job SA does not
need this tool).

**After a works merge** (`clean_catalog.py --merge-works-apply`, `docs/runbooks/works-merge.md`):
when the two copies of a book were credited to two spellings of one author, the merge puts
both author rows on the surviving work. The "same work" condition this tool needs is then
true because of that merge, so run this audit after it, and judge those pairs as the works
merge's doing, not as independent evidence that the two rows are one person.

## 0. Before you start

- **Check no style re-scout execution is running** (`gcloud run jobs executions list
  --job=style-rescout-apply --region=us-central1`, and the thin sweep). The apply also refuses
  on its own while a re-scout apply holds its lock, but a run that starts after the dry run
  changes author style rows and turns the apply into a drift refusal.
- Take an on-demand backup and note its ID (`rollback.md` section 5). The report lists every
  id it changes, but deleted style tags and scout records are not in it.

## 1. Audit (read-only)

The dry run is the audit. It runs in a REPEATABLE READ, READ ONLY transaction and only writes
the report file.

```bash
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
docker run --rm -v "$PWD":/app -w /app --add-host=host.docker.internal:host-gateway \
  -e DATABASE_URL="$PROD_DB_URL" agentic_librarian-app:latest \
  python scripts/repair_author_credits.py --report "data/reports/author-credit-203-audit-$STAMP.json"
```

It prints counts per class and per operation and the SHA-256 of the report. Read the
report's sections:

- `combined_credits`: each combined row, its parts and the row each part resolves to
  (`created: true` when the plan creates it), the works it is on, and the style data deleted
  with it.
- `near_duplicates`: each survivor and the rows merged into it, with the `basis`
  (`initials`, `punctuation`, `word_order`, `spelling`, or `spacing`: the two names are one
  name once spacing and punctuation are removed, "C.G. Drews" / "CG Drews", "LeGuin" / "Le
  Guin", GH #285) and **every work of every row**. A basis is asked of any two rows
  credited on one work, whatever their roles: an author and an illustrator whose names fold
  alike are merged, so read the roles in the listed works.
  A merge moves all of the merged row's works: check that none of them is by a different
  person who happens to share the name. `survivor.chosen_by` is `links` (the row with more
  links) or `operator` (`--survivor`); `survivor.name_after` is the name the row keeps. An
  ALL-CAPS or oddly spaced survivor name ("H. G. PARRY", "Scarlett St.  Clair") is replaced by
  a well-formed variant from the group ("H.G. Parry") and listed as a `rename_author`
  operation. Accents are not judged ("Hernan Diaz" is how his books print it): where the
  better-linked spelling is the wrong one ("Abi Dare" over "Abi Daré"), choose with
  `--survivor` in step 2.
- `style_archive`: the full content of every style row the apply deletes. Legacy links (style
  name, category, attribute type, author name), scouted tags (field, tag name, status,
  provenance, scouted_at), scout records (every column, including the research note and the
  search queries) and blended profiles. Style data is test material and is never thrown out:
  this section and the backup are its copies. It is not part of the hash.
- `report_only` (never applied):
  - `contributor_review`: contributors whose only work in the catalog is this one, on a work
    with other contributors, and not corroborated by a combined credit on the same work. Most
    are real co-authors (a one-off collaboration looks exactly like this). Each entry has a
    `remove_line`.
  - `combined_credit_partial`: a combined row where some part has no author row yet. Planned
    only with `--create-missing-authors` (step 2).
  - `near_duplicate_needs_decision`: equal link counts and a spelling or spacing difference
    ("Cormac Mc Carthy" / "Cormac McCarthy"), so the
    tool cannot tell which spelling is right (resolve with `--survivor`), or a group with two
    names that are not near-duplicates of each other (two different initials; exclude one
    with `--exclude-authors`).
  - `combined_credit_excluded`, `separator_names_left_alone`: rows with a separator that are
    left alone (organizations, "Last, First" names, parts that match no author).

Coarse SQL equivalents, for a quick look through a read-only session
(`BEGIN TRANSACTION READ ONLY; ... ROLLBACK;`). They are supersets: the dry run applies the
suffix, organization and "Last, First" guards and the same-work rule on top.

```sql
-- Combined-credit candidates: separator-shaped names, with how many parts have a row.
WITH parts AS (
  SELECT a.id, a.name, trim(p) AS part
  FROM authors a, regexp_split_to_table(a.name, '\s*,\s*|\s+&\s+|\s+and\s+', 'i') AS p
  WHERE a.name ~* '(,|\s&\s|\sand\s)' AND trim(p) <> ''
)
SELECT p.id, p.name, count(*) AS parts, count(m.id) AS parts_with_a_row,
       string_agg(p.part || CASE WHEN m.id IS NULL THEN ' (no row)' ELSE '' END, ' | ') AS detail
FROM parts p LEFT JOIN authors m ON lower(m.name) = lower(p.part) AND m.id <> p.id
GROUP BY p.id, p.name
ORDER BY count(m.id) = count(*) DESC, p.name;

-- Near-duplicate candidates: two authors on one work sharing a first or last word.
WITH n AS (
  SELECT id, name, lower(regexp_replace(name, '^.*\s', '')) AS last_word,
         lower(split_part(name, ' ', 1)) AS first_word
  FROM authors
)
SELECT DISTINCT w.id AS work_id, w.title, n1.name AS name_1, n2.name AS name_2
FROM work_contributors c1
JOIN work_contributors c2 ON c2.work_id = c1.work_id AND c1.author_id < c2.author_id
JOIN n n1 ON n1.id = c1.author_id
JOIN n n2 ON n2.id = c2.author_id
JOIN works w ON w.id = c1.work_id
WHERE n1.last_word = n2.last_word OR n1.first_word = n2.first_word
ORDER BY w.title;

-- Contributor review: one-work contributors on works with other contributors.
WITH per_author AS (SELECT author_id, count(DISTINCT work_id) AS n FROM work_contributors GROUP BY author_id),
     per_work AS (SELECT work_id, count(DISTINCT author_id) AS n FROM work_contributors GROUP BY work_id)
SELECT w.title, a.name, wc.role, wc.work_id, wc.author_id
FROM work_contributors wc
JOIN per_author pa ON pa.author_id = wc.author_id AND pa.n = 1
JOIN per_work pw ON pw.work_id = wc.work_id AND pw.n > 1
JOIN authors a ON a.id = wc.author_id
JOIN works w ON w.id = wc.work_id
ORDER BY w.title, a.name;

-- Style data riding on separator-shaped author rows.
SELECT a.name, r.outcome, r.scouted_at,
       (SELECT count(*) FROM author_scouted_style_tags t WHERE t.author_id = a.id) AS scouted_tags
FROM authors a JOIN style_scout_records r ON r.author_id = a.id
WHERE a.name ~* '(,|\s&\s|\sand\s)'
ORDER BY a.name;
```

## 2. Decide, then plan again

Write the decisions as files (local or `gs://`):

- `remove-links.txt`: one `<work_id> <author_id> <role>` per line, copied from the
  `remove_line` of each `contributor_review` entry you judge wrong, or written by hand for a
  wrong contributor not on that list (Harper L. Woods is on two works, so she is not listed).
  `#` starts a comment. Check the book at a source you trust before naming a link.
- `exclude.txt` (optional): one author UUID per line: rows the plan must not touch (a
  near-duplicate pair that is really two people, a combined row you want to look at later).
- `--survivor <author_id>` (repeatable): the row, with its name, that survives its detected
  near-duplicate group. It also turns a `near_duplicate_needs_decision` spelling pair into a
  planned merge ("Gabrielle Zevin" over "Grabrielle Zevin"). It cannot create a merge: an
  author in no detected group, two survivors in one group, or a group with conflicting names
  is refused. The choices are recorded in the report's inputs and hashed with the plan.

```bash
docker run --rm -v "$PWD":/app -w /app --add-host=host.docker.internal:host-gateway \
  -e DATABASE_URL="$PROD_DB_URL" agentic_librarian-app:latest \
  python scripts/repair_author_credits.py --report "data/reports/author-credit-203-plan-$STAMP.json" \
  --remove-links data/reports/remove-links.txt --exclude-authors data/reports/exclude.txt   --survivor <author_id> --survivor <author_id>
```

Add `--create-missing-authors` to also split the `combined_credit_partial` rows, creating
the parts that have no row (only when at least one part has a row and the others are full
names). The created rows are scouted by the next re-scout (`never_scouted`).

The plan refuses (exit 1, nothing written) when a listed link does not exist, a line repeats,
an excluded author is also named for removal, a removal would leave a work with no
contributor or no Author credit, or a removal contradicts a split or merge that would link
the same author again.

Review this report exactly as in step 1, plus `link_removals` and `orphans_retired`. The
owner approves it by its SHA-256 (printed). Do not edit the file.

## 3. Apply (owner's go-ahead for this report)

```bash
docker run --rm -v "$PWD":/app -w /app --add-host=host.docker.internal:host-gateway \
  -e DATABASE_URL="$PROD_DB_URL" agentic_librarian-app:latest \
  python scripts/repair_author_credits.py --apply \
  --report "data/reports/author-credit-203-plan-$STAMP.json" --expect-report-sha256 <the SHA-256>
```

One transaction. It takes the tool's lock, refuses if a style re-scout apply holds its lock,
locks `authors`, `work_contributors` and `author_styles` against writers (enrichment waits;
it gives up after 10 seconds behind another writer), takes each listed author's style lock,
re-plans from the report's recorded inputs and applies only if the operations are exactly the
reviewed ones. It prints the count of each operation and every deleted author id; the counts
must equal the report's `summary.by_operation`.

It refuses, changing nothing (exit 1, `REFUSED:` with every differing operation listed both
ways), when anything moved since the dry run: a new link to a combined or merged row (live
enrichment), a link that vanished, a repoint that became a drop because the survivor gained
that credit, a style scout stored for a listed author, a different survivor, a survivor or
merged row renamed. Plan again to a
new path, review, approve that one. Running an applied report a second time also refuses (its
plan no longer exists); that is expected.

## 4. Verify

Run the audit again to a new path. Expect `combined_credits`, `near_duplicates` and
`link_removals` to be empty, except:

- a split can put two near-duplicate names on one work for the first time ("Edward W.
  Robertson & X" split beside "Edward Robertson"): the second audit finds them. Repeat until
  the planned sections are empty;
- report-only entries you chose not to act on stay listed.

The retired rows had style scout records; the real authors that replace them are picked up
by the next re-scout plan as `never_scouted` where they have none.

## Rollback

There is no undo tool. The report holds every link, legacy style row and author id it
changed, and `style_archive` holds the full content of every deleted style row (legacy
links, scouted tags, scout records, blends), so all of it can be put back by hand from the
report. Anything larger: restore the backup from step 0 (`rollback.md` section 5).
