"""Give the works already in the catalog their series links, and correct one work's link
(GH #300; ADR-105). Plan, report, apply.

Since PR #317 a book that is ADDED gets its series links from the fast pass. The works that
were there before have none. This tool asks, for each of them, what the write path asks, and
writes what the write path would have written:

* **Hardcover first**, through the scout's own lookup (`HardcoverScout.search`: the title
  search, the pick among its hits, the book request with its series links) and the scouts' own
  wrong-book guard (`record_guard.judge_record`). The format asked for is "ebook": series links
  do not depend on it, and it is the request with the fewest parts.
* **The title's label** ("Unsouled (Cradle, #1)", `names.label_links`). A stored title loses its label
  once the links carry it (ADR-129). What the label said is then read back from the links whose place is
  not Hardcover's word: the label's own (`title_label`) and the owner's, which stand in for it
  (`label_of`). Without that, a book whose label Hardcover disputes would look undisputed to a later
  run, which would then plan the links the dispute holds back.
* **Open Library only for a book whose label disagrees with Hardcover**, as the third voice
  of the two-of-three vote (`series/compare.py`; its subjects by `compare.subjects_wanted`,
  the rule the fast pass uses).

No model is asked anything, and nothing is paid for.

WHICH BOOK (the part that matters most). The write path has just looked the book up under
the author the reader gave. This tool starts from a stored title and the work's Author
credits, and a wrong match would write another book's series. So:

* a work is asked about under EACH of its Author credits, in name order, at most
  `MAX_CREDITS`. An arbitrary first credit can be a wrong one (a publisher credited as
  Author starved a lookup, GH #304): the guard then refuses the right record, because that
  credit is not among its contributors;
* every answer goes through the guard as it is, with the stored title and the credit asked
  under. A refused record contributes nothing;
* the record must also LIST the credit it was asked under (`why_not_this_book`, which is
  the write path's `ScoutManager.supporting`). The guard accepts a direct title match on a
  record that lists no contributor at all, and the scout ranks such a hit above hits by
  other authors: asked under an author Hardcover does not list, a same-titled record that
  names nobody was accepted and its series planned (PR #319 review). The record's
  contributors are kept in the answer and shown for every linked work. Open Library's
  record is held to the same rule before it votes;
* the answers accepted that way must be ONE Hardcover book. When two credits lead to two
  different books the work is `ambiguous` and is treated as not found;
* a work whose title ends in a bracket the label reader cannot read ("(Volume 2)",
  "(Graphic Novel)", "(Omnibus)") is NEVER linked (`title_bracket_not_read`): the title
  match and every search drop a trailing bracket, so the record that comes back is the base
  title's, with nothing to dispute it. The one exception: the accepted record's own title
  is the stored title in full, bracket included ("We Are Legion (We Are Bob)");
* `no_record`, `refused` and `ambiguous` are "Hardcover does not know this work": no link of
  Hardcover's is planned. Such a work is linked from its own title's label when it has one,
  as the write path does, and is listed either way;
* a request that FAILED (an outage, a bad key, the daily limit) is never read as "no record"
  or "no series": nothing at all is planned for that work, label included, and the dry run
  writes no report while more than `--allow-failed` works are in that state. So is a request
  Hardcover REFUSED, under any of the work's credits: answered with GraphQL `errors` (HTTP
  200; the scout itself carries on with no data, which reads as "no such book"), or a
  search answered without a list of hits, or a book request answered without a list of
  books (an empty list is an answer). One refusal is not a failure: of a part of the
  BOOK request that the scout's own retry then left out, when the record still came back
  with its series links (the scout drops its newest part first, GH #304). An answer that
  came back without the series part is a failure.

BOUNDED AND RESUMABLE. Hardcover documents 60 requests a minute and 5,000 a day on the free
plan (read 2026-12-24; not measured). The dry run spaces its requests `--request-interval`
seconds apart (default 1.2), stops before it would pass `--max-requests` (default 3000, for
ONE run: two runs on a day can pass the day's limit, and the key is the app's own, so both
limits are shared with production), and stops after `--stop-after-failures` works in a row
fail. A credit costs two requests, three when Hardcover's first search page lacks the book
(GH #230), and at worst five (`WORST_REQUESTS_PER_CREDIT`). Every answer is appended to `--checkpoint`, a
local JSON-lines file, and flushed to disk before the next request, so a run that dies or
stops keeps what it fetched: the same command with the same checkpoint asks only what is
missing. A failed answer is not kept as final and is asked again. A kept answer is used only
while the work's title and Author credits are what was asked; a title that has lost its series label since
is the same question, because every source is searched for the title without it. The file names the database
it was made against; a rehearsal's answers (a local copy of prod holds the same works under
the same ids) are used for prod only with `--accept-checkpoint-database`.

THE PLAN is the writer's own (`service.plan_writes`), run against the rows as the plan's
earlier operations leave them, in two rounds over every work: the links that carry a
Hardcover series id first, then the id-less ones (a label's), so a label finds the Hardcover
row its author's other books were just linked to. Round two runs to a fixpoint, so that it
does not depend on the works' ids: a link that finds a row is planned before any link that
would create one, and after every creation the links that can now find that row go first.
An id-less link plans nothing when the work already holds a link to a row of its key, and
nothing when the author has TWO Hardcover series of that key (`label_between_series`: no
rule says which is meant). A second plan from the catalog a plan leaves plans nothing, and
the same books under other work ids get the same links (both are unit tests over seeded
random catalogs).

THE REPORT lists, per work, every link that would be written (series, position, source, who
agreed), every dispute and how the vote came out, and the classes below (`CLASSES`, repeated
in the report). Classification is by structure only (CLAUDE.md rule 7): what Hardcover
answered, whether the stored title ends in a label the parser reads, and how the two compare.
No sometimes-filled column decides anything. The style scout's stored note also states a
series; it is model text, shown beside the planned links as a cross-check, and never causes
a write or a vote.

CORRECTIONS (`--corrections <file>`). Two works at different positions of one series are
never merged by the works merge, promoted pair or not; when one of the two links is wrong
this is the reviewed way to fix it, through the same gate:

    set <work_id> <series_id> <position>      a place: 3, 2.5, 1-3 (a compilation), or - (unknown)
    set <work_id> <series_id> 3 compilation   a compilation whose range is not known
    remove <work_id> <series_id>

`set` rewrites the work's link to that series as the operator's (source `operator`, which no
scout and no merge changes for a weaker one), or adds it when the work has none. `remove`
deletes the link. `--corrections-only` plans the corrections and nothing else, and asks no
source. With the links plan, a correction comes first: a link the operator set is left
alone, and a link the operator removed is not planned again while the file names it. The
database cannot record "not in this series", so the file is the record: pass it to every
later dry run (the runbook says where it is kept).

THE OWNER'S RULINGS (ADR-110), in the same file and through the same gate. A series is named
by its row id or as ``hardcover:<id>`` (the row holding that id, its own or one a merge folded
in, so the line still names it after a merge):

    link <work_id> <hardcover:ID | -> <place> <name>   the work is in this series at this place;
        the row is found as the writer finds it, and CREATED under the owner's name when none
        exists (a book whose sources did not agree, a work Hardcover does not know). The stored
        operator's link then stands in for the work's label OF THAT SERIES (the same key, or
        the same but for a trailing kind word): `service.stood_in_by_operator`, read from the
        database, so a run without the file does the same. Through a merged Hardcover id the
        link goes to the surviving row, and the report says so
    name <series> <name>                 the owner's name; the old key becomes an alias, the
        Hardcover id stays, and no adoption renames it back
    merge <series> into <series>         every link moves; one link is kept where a work is in
        both at one place (the works merge's rule); the merged row's keys and Hardcover ids
        become the survivor's aliases, and the row is deleted. NOT planned (listed under
        `merges_blocked`) when a work is at different places in the two, when both rows
        carry Hardcover ids and share a work (an umbrella and its arc), or when a row is
        ruled not a series
    not_a_series <series>                every link to the row is deleted and the row is kept,
        marked. What it holds back from then on (`service.ruled_out_row`): a row with a
        Hardcover id, links by those ids only; a row with none, links of its exact name (case
        and spacing aside) unless the link would be written to a live row of the book's
        author of that key (a Hardcover link: only one with no Hardcover id). It never
        blocks a `link` ruling to another row. A file that links a work to the row, directly
        or through a row the same file merges into it, refuses. The report says it in a sentence per row
        (`holds_back`) and lists the rows that share its key or name (`related_rows`)
    restore <series>                     the undo of not_a_series; the links come back from the
        sources at the next dry run

Kinds are planned in that order (restore first), after the corrections and before any source's
link. A line already in force plans nothing, and a merge records the merged row's id
(`merged_series_ids`) as well as its Hardcover id, so the file is kept and passed every time:
a line that names a merged row by either id reaches the survivor. A `merge` line is then in
force (as is every line of an applied chain), a `link` and a `set` act on the survivor (the
report says so), and a `remove`, `name`, `not_a_series` or `restore` line through a merged
id plans NOTHING (`superseded_by_merge`: it was about another row; a `remove` followed to the
survivor deleted the book's right link there); "through a merged id" is read from `alias_hardcover_ids`, which
keeps the id a survivor with none took as its own, so a line never changes meaning after the
merge. Merge lines that lead back to where they started refuse the file, and so do two lines
about one work's link to one row, compared by the row each reaches once the file's merges are
planned (`_one_line_per_link`).
Two report-only lists serve the rulings and plan nothing: `merge_candidates` and
`dismissal_candidates`. Rows with no work are listed there and never deleted (only a merge
deletes a row).

THE GATE (CLAUDE.md rules 6 and 7). The dry run reads in a REPEATABLE READ, READ ONLY
transaction and closes it before the first request: no session is open during any request
(ADR-059). When the sources have answered it reads the catalog again, the same way, and
plans from that: asking takes the better part of an hour and books are added meanwhile.
It writes a JSON report (local or ``gs://``, never overwritten) whose inputs
(every recorded answer, the corrections) and tagged operation tokens are hashed together.
Every token names its rows by id and carries the series row as the plan saw it (Hardcover
id, key, name) and the link in full, so a renamed series, a changed link or an operation
that flipped (a link that became an adoption) is a different token. A correction's token
also carries the work's title and Author credits as reviewed (the links plan has its
recorded answer for that). ``--apply --report <r>
--expect-report-sha256 <sha>``, in one transaction: this tool's advisory lock, both tables
locked against writers, a re-plan from the report's recorded answers against the database
as it now is, and a refusal unless the operations equal the reviewed ones in both
directions. THE APPLY MAKES NO NETWORK REQUEST and builds no scout. The writes go out kind by
kind (`service.apply_planned_writes`): the new series rows and the links as bulk inserts,
500 rows a statement; an adoption and an upgrade as one statement each (a first run has
none). So the tables are locked for seconds; a transaction left idle is ended by the server
after 60 seconds; and the live write path waits at most `service.SERIES_LOCK_WAIT` for the
lock, then stores its book without links and says so in one warning.

SCHEMA. Runs against the schema at head: it needs the tables of migration `e1f2a3b4c5d6`
and the rulings columns of `f2a3b4c5d6e7`, and refuses without either. It is not a migration gate, so there is no earlier schema it must
tolerate (CLAUDE.md rule 11). Every statement names its columns; both series tables are
read as Core tables and written only through `series/service.py`, their only writer.

Residuals, named so nobody assumes otherwise:
- Two different books with one title, by an author of the same name, pass the guard (its
  own residual). The report lists works that resolve to one Hardcover book
  (`same_hardcover_book`) and works at one main-volume position of one series
  (`same_position_candidates`); a wrong match can also show up as neither.
- A work with a wrong Author credit AND no right one is asked under the wrong credit only.
- A work with more than `MAX_CREDITS` Author credits is asked under the first three by name.
- Hardcover is trusted where the title has no label, as in every chat lookup.
- A Hardcover record that lists no series is not "in no series"; such a work with no label
  gets no link and is only counted.
- `not_settled` covers two things the vote cannot tell apart: Open Library did not answer
  (asked again by the next dry run with the same checkpoint) and Open Library has no record
  the guard accepts (asking again changes nothing). The report says which.
- The request counts are requests this tool handed to the scouts. The HTTP adapter under
  Hardcover's scout resends a 429 or 5xx up to three times; those are not counted.
- A `remove` is undone by a later dry run that is not given the corrections file. A links
  dry run must be given the file or `--no-corrections`, so it cannot be left out by
  forgetting; it can still be left out on purpose.
- A degraded Hardcover search that answers a well-formed EMPTY list of hits cannot be told
  from "no such book": the work is `no_record` and is not asked again from that checkpoint.
  The runbook compares the full run's share of `no_record` with the trial's before approving.
- While the dry run runs it takes about 50 of the key's 60 requests a minute: production's
  own lookups in that hour can be refused (429), and those books are added without series.
- How many works need Open Library (a label that disagrees with Hardcover) has not been
  counted; the run prints the number before it asks.
- Applying a `--limit` trial and then the full run can leave rows a single run would have
  decided otherwise (a label's own row made before the Hardcover row of that series
  existed; a label linked to the only Hardcover row of its name before a second one
  appeared). `same_key_rows` lists the first kind. Among several id-less rows of one key
  that existed before a run, which one a work joins can depend on the order.
- A `remove` of a link to a row with no Hardcover id holds back, for that work, every link
  to a series of that name, Hardcover's included (`_is_series`): the operator's word is read
  as "not in the series called this". Each is listed (`suppressed_by_correction`); taking
  the line out of the file lets the sources' link through.
- Two rows of one key that both hold books of one author stay two rows; a work linked to
  one is not linked to the other, and no list names such pairs. The series merge joins them.
- A book added between the dry run and the apply can create a series row the report planned
  to create; the apply then refuses (the token differs) and a new dry run is needed. With
  the same checkpoint it costs no request.
- The checkpoint is a plain local file. Its answers are copied into the report, where they
  are hashed and reviewed; an answer kept for weeks is as old as its `asked_at` says.
- Pairs of series that share most of their books (beyond the alternate-order list), the
  "does order matter" flag and the retitle (etl/retitle.py) are not in this tool.
- A bare title whose label AGREED with Hardcover keeps no trace of it: the link is Hardcover's. If
  Hardcover's place changes later, that is listed (`stored_link_differs`) and no longer a dispute.
- A book whose title never had a label and that holds a link of the owner's is compared the same way, so
  what Hardcover adds to it later is held back while the two disagree.
- Rulings: a merge does not carry an order decision (nothing writes one yet) nor the merged
  row's `main_books_count`; a `name` does not change how `compare.find_disputes` compares a
  label with Hardcover (by key, not by a row's aliases), so a label of the owner's name beside
  Hardcover's other name is still a dispute, settled or listed as before; the corrections
  file is checked before any source is asked by planning it as the run will
  (`check_operator_file`), but without the sources' answers, so a line that only fails
  against an answer (none is known today) would still refuse after the asking.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from decimal import Decimal
from functools import cached_property
from pathlib import Path
from typing import Any
from uuid import UUID, uuid5

from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError, OperationalError
from sqlalchemy.orm import Session

from agentic_librarian.db.models import Author, StyleScoutRecord, Work, WorkContributor
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.etl import merge_repair, report_store, series_link_merge
from agentic_librarian.etl.merge_repair import (
    LOCK_TIMEOUT,
    READ_ONLY_SNAPSHOT,
    TRANSACTION_READ_ONLY,
    DriftError,
    PlanError,
    RepairRefusedError,
    ReportError,
    Token,
    canonical,
    check_report_pin,
    input_lines,
    location,
    read_text,
)
from agentic_librarian.etl.style_rescout import database_label
from agentic_librarian.scouts import open_library
from agentic_librarian.scouts.errors import SourceUnavailableError
from agentic_librarian.scouts.metadata_scout import HARDCOVER_LOOKUP_VERSION, ScoutManager
from agentic_librarian.scouts.record_guard import contributor_names, judge_record
from agentic_librarian.series import compare, names, service
from agentic_librarian.series.names import OPERATOR, TITLE_LABEL, SeriesLink
from agentic_librarian.series.service import SERIES, WORK_SERIES, AddLink, AdoptSeries, CreateSeries, SeriesRow

TOOL_NAME = "series-links-backfill-300"
# 2: the inputs carry the owner's rulings (ADR-110). A version 1 report is refused: plan again.
FORMAT_VERSION = 2
CHECKPOINT_VERSION = 1
AUTHOR_ROLE = "Author"

# Advisory-lock class of this tool's apply (72, 85, 163, 173, 203, 204 and 236 are taken;
# 300 is the series writer's per-key class).
LOCK_NAMESPACE = 301
TOOL_LOCK = text("SELECT pg_try_advisory_xact_lock(:namespace, hashtext('series-links-backfill-apply'))")
# Every writer of these waits until the apply commits; readers do not. (The live write
# path waits at most `service.SERIES_LOCK_WAIT` and then stores the book without its links.)
LOCK_TABLES = text("LOCK TABLE series, work_series IN SHARE ROW EXCLUSIVE MODE")
# A stalled operator CLIENT (a laptop asleep, a process stopped between two statements)
# must not hold that lock: the server ends a transaction that sits idle this long, and
# everything rolls back. It does not fire while a statement is in flight; a statement that
# hangs is not covered by this.
IDLE_TIMEOUT = text("SET LOCAL idle_in_transaction_session_timeout = '60s'")

ASK_FORMAT = "ebook"
MAX_CREDITS = 3
# One credit costs the search and the book request; a second search when the first page does
# not hold the book by its own title and the author (GH #230); and at worst two more book
# requests: the scout asks again without the editions that have no language (GH #304), and
# again without the series part. test_series_backfill_run.py pins this to the scout's own chain.
WORST_REQUESTS_PER_CREDIT = 5
DEFAULT_REQUEST_INTERVAL = 1.2
DEFAULT_MAX_REQUESTS = 3000
DEFAULT_STOP_AFTER_FAILURES = 3
OPEN_LIBRARY_STOP_AFTER_FAILURES = 3
PROGRESS_EVERY = 50

# What a plan covers.
LINKS = "links"
CORRECTIONS_ONLY = "corrections_only"
SCOPES = (LINKS, CORRECTIONS_ONLY)

# Hardcover's answer for one work.
FOUND = "found"
NO_RECORD = "no_record"
REFUSED = "refused"
AMBIGUOUS = "ambiguous"
FAILED = "failed"
HARDCOVER_STATUSES = (FOUND, NO_RECORD, REFUSED, AMBIGUOUS, FAILED)
OPEN_LIBRARY_STATUSES = (FOUND, NO_RECORD, REFUSED, FAILED)

# The class of a work (exactly one each).
HARDCOVER_LINKS = "hardcover_links"
DISPUTED = "disputed"
LABEL_ONLY = "label_only"
NO_SERIES_KNOWN = "no_series_known"
NOT_FOUND_NO_LABEL = "not_found_no_label"
BRACKET_NOT_READ = "title_bracket_not_read"
HARDCOVER_FAILED = "hardcover_failed"
NO_AUTHOR_CREDIT = "no_author_credit"
STALE_ANSWER = "stale_answer"
NOT_ASKED = "not_asked"
WORK_CLASSES = (
    HARDCOVER_LINKS,
    DISPUTED,
    LABEL_ONLY,
    NO_SERIES_KNOWN,
    NOT_FOUND_NO_LABEL,
    BRACKET_NOT_READ,
    HARDCOVER_FAILED,
    NO_AUTHOR_CREDIT,
    STALE_ANSWER,
    NOT_ASKED,
)

CLASSES = {
    HARDCOVER_LINKS: (
        "Hardcover has a record the wrong-book guard accepts and it lists series; the title has no label, or "
        "every entry of its label agrees. PLANNED: all of Hardcover's links (a place the label supplied where "
        "Hardcover gave none is stored with source title_label)."
    ),
    DISPUTED: (
        "As above, but an entry of the title's label disagrees with Hardcover: another position, or a series "
        "Hardcover does not list. Open Library was asked and two of three decide; see 'disputes' for each "
        "outcome. label_outvoted, hardcover_outvoted and possible_second_name are PLANNED as the vote says; "
        "no_two_agree and not_settled store NOTHING for the book (for the disputed series only when another "
        "entry of the label agrees)."
    ),
    LABEL_ONLY: (
        "Hardcover has no record, a record the guard refuses, two different books for the work's credits, or "
        "a record that lists no series; the stored title ends in a label the parser reads. PLANNED: the "
        "label's entries, source title_label."
    ),
    NO_SERIES_KNOWN: (
        "Hardcover has an accepted record that lists no series, and the title has no label. Nothing is "
        "planned. Counted only: some of these are in a series this run could not see."
    ),
    NOT_FOUND_NO_LABEL: (
        "Hardcover does not know the work (no record, refused, or ambiguous) and the title has no label. "
        "Nothing is planned; listed under report_only.hardcover_not_found."
    ),
    BRACKET_NOT_READ: (
        "The title ends in a bracket that is not a series label the parser reads: '(Volume 2)', '(Graphic "
        "Novel)', '(Omnibus)', or a bracket that is part of the title. The sources are searched for the title "
        "without it and answer with the base book's record, which nothing here can tell from the right one. "
        "Nothing is planned, whatever Hardcover answered; listed under report_only.title_bracket_not_read "
        "with the record that was found, for the owner. NOT this class: a work whose accepted Hardcover "
        "record carries the stored title in full, bracket included ('We Are Legion (We Are Bob)')."
    ),
    HARDCOVER_FAILED: (
        "The request failed (an outage, a bad key, the daily limit), was answered with errors or without the "
        "list it was asked for (hits, books), or came back without its series part. "
        "Never read as 'no series': nothing is planned, the title's label included. Asked again by the next "
        "dry run with the same checkpoint."
    ),
    NO_AUTHOR_CREDIT: "The work has no Author credit to ask with or to tie a series to. Nothing is planned.",
    STALE_ANSWER: (
        "The work's title or Author credits changed since it was asked about, or the work is gone. Nothing is "
        "planned, and the next dry run asks about it again. A work that goes stale AFTER the report was "
        "written loses its planned operations, and the apply then refuses the report."
    ),
    NOT_ASKED: "No answer is recorded for the work (beyond --limit, or added since). Nothing is planned.",
    "a_title_without_its_label": (
        "Not a class. A stored title loses its label once the links carry it (ADR-129). Wherever these texts say "
        "'the title's label', such a title's label is read back from the stored links whose source is title_label "
        "or operator."
    ),
    "report_only": {
        "no_two_agree": "A dispute no two sources agree on. Nothing stored; for the owner's ruling.",
        "label_outvoted": (
            "Every dispute the title's label lost: Hardcover's links are PLANNED and contradict the reader's "
            "own file. Read each one before approving."
        ),
        "title_bracket_not_read": "Works of that class, with Hardcover's record and the series it lists.",
        "not_settled": (
            "A dispute Open Library gave no usable answer to. 'open_library' says why: failed or not_asked "
            "(the next dry run asks again), no_record or refused (asking again changes nothing), or found "
            "(its record says nothing on series and its editions or subjects could not be read)."
        ),
        "hardcover_not_found": "Works Hardcover does not know, with the guard's reason; label_used says "
        "whether the title's label was planned instead. An ambiguous work carries a note.",
        "hardcover_failed": "Works whose request failed. Nothing is planned for them.",
        "no_author_credit": "Works with no Author credit.",
        "stored_link_differs": "The work already has a link to the series at another place than the plan "
        "would write. Never changed by this tool; a correction is the way to change it.",
        "links_without_position": "Planned links that name a series with no position.",
        "compilations": "Planned links for a volume that holds several books of the series.",
        "same_hardcover_book": "Works whose accepted answers are one Hardcover book: duplicate works, or "
        "one of them matched wrongly.",
        "same_position_candidates": "Works that share an Author credit and sit at the same main-volume "
        "position of one series, and at different positions in no series they share: the same book under "
        "two titles, or a wrong match.",
        "same_key_rows": "Series rows of one name (key), at least one of them unknown to Hardcover, that "
        "hold books of one author: one series stored twice. A work linked to one is not linked to the "
        "other. For a merge ruling (ADR-110).",
        "label_between_series": "Works Hardcover does not know (or lists no series for) whose label names a "
        "series the author has TWO Hardcover series for (names that fold to one key). Nothing says which is "
        "meant: not linked (linked_to is null). A correction can link it once the owner has decided. A work "
        "whose label was linked to one of them earlier, when there was only one, is listed too, with the row "
        "it holds (linked_to); that link is left as it is.",
        "unread_label_forms": "Titles that seem to carry a series in a form the label reader does not read "
        '(", Dowser #1", "(Lunar Chronicles Book 3)"). No link is planned from them.',
        "style_note_says_otherwise": "Works with planned links whose stored style-scout note names another "
        "series, another position or none. Model text: a cross-check only.",
        "suppressed_by_correction": "Links not planned because the corrections file removes them, or because a "
        "link ruling for the work stands in for its title's label (a link without a Hardcover series id).",
        "held_back_not_a_series": "Links the sources give to a series the owner ruled is not a series (by its "
        "Hardcover id, or by its name for any author's book). Never written.",
        "ruled_series_hardcover_knows": "A warning, nothing refused: a link line without a Hardcover id "
        "(`-`) whose row has none, for a work Hardcover files under a series the file does not link it to. A "
        "later links run then makes a second row for Hardcover's series beside the owner's; if they are one "
        "series, write the line with hardcover:<id>.",
        "relinked_after_merge": "Links this plan writes from a work to a kept row through a Hardcover id or a "
        "name a merge folded into it, while the file removes that work from the merged row: that removal is "
        "superseded by the merge and holds nothing back. To keep the book out, add a remove line naming the "
        "kept row.",
        "merges_blocked": "Merge rulings not planned: a work sits at different places in the two rows (two "
        "volumes, or a compilation beside a single volume); both rows carry Hardcover ids and share a book (an "
        "umbrella series and its arc, which Hardcover lists as two); or a row is ruled not a series. Correct a "
        "wrong link with a set or remove line, then plan again.",
        "merge_candidates": "Pairs of rows that look like one series, for the owner's merge rulings (nothing is "
        "planned from this list). same_name: one key and an author in common, unless both carry Hardcover ids "
        "and share a book (an umbrella and its arc). name_with_kind_word: a row Hardcover does not know whose "
        "key equals another row's of the same author once a trailing duet, duology, trilogy, quartet, saga or "
        "series is dropped. Never across authors.",
        "dismissal_candidates": "Rows that may not be series for this catalog, for the owner's not_a_series "
        "rulings (nothing is planned from this list): no_position (no link has a position: an imprint or a "
        "universe), alternate_order (the name marks another ordering, and another row holds more than half of "
        "its works), no_work (no work is linked; this tool never deletes such a row).",
        "stale_answers": "Recorded answers that no longer match the work.",
        "not_asked": "Work ids with no recorded answer.",
    },
}

# Operation names, each a token's first element.
CREATE_SERIES = "create_series"
ADOPT_SERIES = "adopt_series"
LINK = "link"
UPGRADE_LINK = "upgrade_link"
CORRECT_LINK = "correct_link"
ADD_OPERATOR_LINK = "add_operator_link"
REMOVE_LINK = "remove_link"
# The owner's rulings (ADR-110). A `link` ruling's link is an ADD_OPERATOR_LINK or a
# CORRECT_LINK, as a correction's is.
CREATE_RULED_SERIES = "create_ruled_series"
NAME_SERIES = "name_series"
MERGE_MOVE_LINK = "merge_move_link"
MERGE_DROP_LINK = "merge_drop_link"
# In a merge_drop_link token, where the kept row's link would be: there is none, because the
# file's own `remove` of that work from the kept row is why the merged link is dropped.
REMOVED_BY_FILE = "removed_by_file"
MERGE_REPLACE_LINK = "merge_replace_link"
MERGE_SERIES = "merge_series"
UNLINK_NOT_A_SERIES = "unlink_not_a_series"
NOT_A_SERIES = "not_a_series"
RESTORE_SERIES = "restore_series"
OPERATIONS = (
    CREATE_SERIES,
    ADOPT_SERIES,
    LINK,
    UPGRADE_LINK,
    CORRECT_LINK,
    ADD_OPERATOR_LINK,
    REMOVE_LINK,
    CREATE_RULED_SERIES,
    NAME_SERIES,
    MERGE_MOVE_LINK,
    MERGE_DROP_LINK,
    MERGE_REPLACE_LINK,
    MERGE_SERIES,
    UNLINK_NOT_A_SERIES,
    NOT_A_SERIES,
    RESTORE_SERIES,
)

AMBIGUOUS_NOTE = (
    "If the records are one book entered twice at Hardcover, a `link` ruling in the corrections file links the "
    "work, and creates its series row when none exists (ADR-110)."
)

SET = "set"
REMOVE = "remove"
COMPILATION = "compilation"

# The kinds of ruling, in the order a plan takes them (whatever the order of the lines): a
# restore first (a link may then name the row), then links (they may create the row a name
# or a merge names by its Hardcover id).
RESTORE_RULING = "restore"
LINK_RULING = "link"
NAME_RULING = "name"
MERGE_RULING = "merge"
NOT_A_SERIES_RULING = "not_a_series"
RULING_KINDS = (RESTORE_RULING, LINK_RULING, NAME_RULING, MERGE_RULING, NOT_A_SERIES_RULING)
HARDCOVER_REF = "hardcover:"
NO_SERIES_ID = "-"
INTO = "into"

_NEW_SERIES_NAMESPACE = UUID("6f1c2f0e-3d0b-5a50-9d53-300000000300")
_PLACE_RANGE = re.compile(r"^(\d+(?:\.\d+)?)-(\d+(?:\.\d+)?)$")
_PLACE_SINGLE = re.compile(r"^\d+(?:\.\d+)?$")

_NUMBER_WORDS = "one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve"
# What looks like a series marker in a title the label reader found no label in.
_UNREAD_MARKERS = (
    re.compile(r"#\s*\d+(?:\.\d+)?"),
    re.compile(
        rf"\b(?:book|bk\.?|vol\.?|volume|part|number|episode)\s+#?(?:\d+(?:\.\d+)?|{_NUMBER_WORDS})\b", re.IGNORECASE
    ),
    re.compile(r"[(\[][^()\[\]]*\d[^()\[\]]*[)\]][\s.,;!]*$"),
)
MAX_MARKER_TITLE_CHARS = 500
_TRAILING_BRACKET = re.compile(r"[(\[][^()\[\]]*[)\]][\s.,;!]*$")


# --- what is read ---------------------------------------------------------------------------------


def _number(value: Decimal | None) -> str:
    return "-" if value is None else f"{value.normalize():f}"


def _decimal_text(value: Decimal | None) -> str | None:
    return None if value is None else f"{value.normalize():f}"


@dataclass(frozen=True)
class WorkRow:
    """A work as the plan sees it: its title and its Author-credited names, sorted."""

    title: str
    authors: tuple[str, ...] = ()


@dataclass(frozen=True)
class LinkRow:
    """One stored (or planned) `work_series` row, in full."""

    series_id: UUID
    position: Decimal | None = None
    position_end: Decimal | None = None
    position_text: str | None = None
    is_compilation: bool = False
    source: str = names.HARDCOVER
    agreed_with: str | None = None

    @classmethod
    def of(cls, series_id: UUID, link: SeriesLink) -> LinkRow:
        return cls(
            series_id,
            link.position,
            link.position_end,
            link.position_text,
            link.is_compilation,
            link.source,
            link.agreed_with,
        )

    @property
    def place(self) -> tuple[Decimal | None, Decimal | None, bool]:
        return (self.position, self.position_end, self.is_compilation)

    def signature(self) -> str:
        """The link exactly, for a token: any change to it changes the token."""
        kind = COMPILATION if self.is_compilation else "single"
        return "|".join(
            (
                _number(self.position),
                _number(self.position_end),
                self.position_text or "-",
                kind,
                self.source,
                self.agreed_with or "-",
            )
        )

    def stored(self) -> service.StoredLink:
        return service.StoredLink(
            self.series_id, self.position, self.position_end, self.source, self.agreed_with, self.is_compilation
        )

    def to_json(self) -> dict[str, Any]:
        return {
            "position": _decimal_text(self.position),
            "position_end": _decimal_text(self.position_end),
            "position_text": self.position_text,
            "is_compilation": self.is_compilation,
            "source": self.source,
            "agreed_with": self.agreed_with,
        }


@dataclass(frozen=True)
class Catalog:
    """The rows a plan is made from. Work ids are canonical strings (they are JSON keys and
    token parts); series ids are UUIDs, as the writer takes them.

    Attributes:
        works: Every work, by id.
        series: Every series row, `author_keys` left empty (the plan derives them from the
            links, as the writer does).
        links: Work id to its stored links.
    """

    works: Mapping[str, WorkRow]
    series: tuple[SeriesRow, ...] = ()
    links: Mapping[str, tuple[LinkRow, ...]] = field(default_factory=dict)

    @cached_property
    def rows(self) -> dict[UUID, SeriesRow]:
        """The series rows by id."""
        return {row.id: row for row in self.series}


@dataclass(frozen=True)
class NoteSeries:
    """What a work's stored style-scout note says of its series (model text)."""

    series: str | None
    position: Decimal | None = None


# --- the recorded answers ---------------------------------------------------------------------------

_LINK_KEYS = (
    "series_id",
    "name",
    "position",
    "details",
    "compilation",
    "featured",
    "books_count",
    "primary_books_count",
    "is_completed",
)


def _plain(value: object) -> object:
    return value if isinstance(value, str | int | float | bool) or value is None else None


def _recorded_links(raw: object) -> list[dict[str, Any]] | None:
    """Hardcover's series links as the scout gives them, cut to the keys it defines and to
    plain values, so the report holds catalog data and nothing else."""
    if not isinstance(raw, list):
        return None
    return [{key: _plain(link.get(key)) for key in _LINK_KEYS} for link in raw if isinstance(link, dict)]


def _recorded_open_library(raw: object) -> dict[str, Any] | None:
    """`open_library_series` as the scout gives it, cut to what `names.open_library_claims`
    reads."""
    if not isinstance(raw, dict):
        return None
    work = raw.get("work") if isinstance(raw.get("work"), list) else []
    editions = raw.get("editions")
    return {
        "work_key": raw.get("work_key") if isinstance(raw.get("work_key"), str) else None,
        "work": [
            {"name": _plain(entry.get("name")), "position": _plain(entry.get("position"))}
            for entry in work
            if isinstance(entry, dict)
        ],
        "editions": [item for item in editions if isinstance(item, str)] if isinstance(editions, list) else None,
    }


def _strings(raw: object, what: str) -> tuple[str, ...]:
    if not isinstance(raw, list) or not all(isinstance(item, str) for item in raw):
        raise ReportError(f"{what} is malformed: {raw!r}")
    return tuple(raw)


@dataclass(frozen=True)
class HardcoverAnswer:
    """What Hardcover said about one work.

    Attributes:
        status: FOUND (one book, accepted by the guard), NO_RECORD, REFUSED (the guard's
            reasons in `detail`), AMBIGUOUS (two credits gave two accepted books) or FAILED.
        asked_author: The credit the accepted record was found under; "" unless FOUND.
        credits_asked: Every credit asked under, in order.
        book_id: Hardcover's own id of the accepted book.
        record_title: The accepted record's own title, for the reviewer.
        series_links: The record's series links as the scout gave them; None unless FOUND.
        detail: Why it was refused, ambiguous or failed.
        asked_at: When it was asked (UTC).
        contributors: The names the accepted record lists (the credit asked under is one of
            them, or the record is refused), for the reviewer; empty unless FOUND.
    """

    status: str
    asked_author: str = ""
    credits_asked: tuple[str, ...] = ()
    book_id: int | None = None
    record_title: str = ""
    series_links: tuple[Mapping[str, Any], ...] | None = None
    detail: str = ""
    asked_at: str = ""
    contributors: tuple[str, ...] = ()

    def to_json(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "asked_author": self.asked_author,
            "credits_asked": list(self.credits_asked),
            "book_id": self.book_id,
            "record_title": self.record_title,
            "series_links": None if self.series_links is None else [dict(link) for link in self.series_links],
            "detail": self.detail,
            "asked_at": self.asked_at,
            "contributors": list(self.contributors),
        }

    @classmethod
    def from_json(cls, raw: object) -> HardcoverAnswer:
        if not isinstance(raw, dict) or raw.get("status") not in HARDCOVER_STATUSES:
            raise ReportError(f"a Hardcover answer is malformed: {raw!r}")
        if not all(isinstance(raw.get(name), str) for name in ("asked_author", "record_title", "detail", "asked_at")):
            raise ReportError(f"a Hardcover answer is malformed: {raw!r}")
        book_id, links = raw.get("book_id"), raw.get("series_links")
        if book_id is not None and (isinstance(book_id, bool) or not isinstance(book_id, int)):
            raise ReportError(f"a Hardcover answer's book_id is malformed: {raw!r}")
        if links is not None and not (isinstance(links, list) and all(isinstance(link, dict) for link in links)):
            raise ReportError(f"a Hardcover answer's series_links are malformed: {raw!r}")
        if (raw["status"] == FOUND) != (links is not None):
            raise ReportError(f"a Hardcover answer has series links without a found record, or none with one: {raw!r}")
        return cls(
            raw["status"],
            raw["asked_author"],
            _strings(raw.get("credits_asked"), "a Hardcover answer's credits_asked"),
            book_id,
            raw["record_title"],
            None if links is None else tuple(_recorded_links(links) or ()),
            raw["detail"],
            raw["asked_at"],
            _strings(raw.get("contributors"), "a Hardcover answer's contributors"),
        )


@dataclass(frozen=True)
class OpenLibraryAnswer:
    """What Open Library said about one work whose label disagrees with Hardcover.

    Attributes:
        status: FOUND (a record the guard accepts), NO_RECORD, REFUSED, or FAILED (the search
            was not answered, or not sent).
        asked_author: The credit asked under (the one Hardcover's record was found under).
        record: `open_library_series` of the accepted record; `editions` is None when that
            request failed.
        subjects: The work's subjects when they were wanted and fetched, else None.
        failed_requests: Requests of this ask that failed or were not sent. An answer with
            any is not final: the next dry run asks again.
        detail: Why it was refused or failed.
        asked_at: When it was asked (UTC).
    """

    status: str
    asked_author: str = ""
    record: Mapping[str, Any] | None = None
    subjects: tuple[str, ...] | None = None
    failed_requests: int = 0
    detail: str = ""
    asked_at: str = ""

    def to_json(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "asked_author": self.asked_author,
            "record": None if self.record is None else dict(self.record),
            "subjects": None if self.subjects is None else list(self.subjects),
            "failed_requests": self.failed_requests,
            "detail": self.detail,
            "asked_at": self.asked_at,
        }

    @classmethod
    def from_json(cls, raw: object) -> OpenLibraryAnswer:
        if not isinstance(raw, dict) or raw.get("status") not in OPEN_LIBRARY_STATUSES:
            raise ReportError(f"an Open Library answer is malformed: {raw!r}")
        if not all(isinstance(raw.get(name), str) for name in ("asked_author", "detail", "asked_at")):
            raise ReportError(f"an Open Library answer is malformed: {raw!r}")
        failed, record, subjects = raw.get("failed_requests"), raw.get("record"), raw.get("subjects")
        if isinstance(failed, bool) or not isinstance(failed, int) or failed < 0:
            raise ReportError(f"an Open Library answer's failed_requests is malformed: {raw!r}")
        if record is not None and not isinstance(record, dict):
            raise ReportError(f"an Open Library answer's record is malformed: {raw!r}")
        if (raw["status"] == FOUND) != (record is not None):
            raise ReportError(f"an Open Library answer has a record without being found, or none with it: {raw!r}")
        return cls(
            raw["status"],
            raw["asked_author"],
            None if record is None else _recorded_open_library(record),
            None if subjects is None else _strings(subjects, "an Open Library answer's subjects"),
            failed,
            raw["detail"],
            raw["asked_at"],
        )


@dataclass(frozen=True)
class Answer:
    """What the sources said about one work, as asked.

    Attributes:
        work_id: The work.
        title, authors: What was asked (a later change to the work makes the answer stale).
        hardcover: Hardcover's answer.
        open_library: Open Library's, when the label disagreed with Hardcover and it was asked.
    """

    work_id: str
    title: str
    authors: tuple[str, ...]
    hardcover: HardcoverAnswer
    open_library: OpenLibraryAnswer | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "work_id": self.work_id,
            "title": self.title,
            "authors": list(self.authors),
            "hardcover": self.hardcover.to_json(),
            "open_library": None if self.open_library is None else self.open_library.to_json(),
        }

    @classmethod
    def from_json(cls, raw: object) -> Answer:
        if not isinstance(raw, dict) or not isinstance(raw.get("title"), str):
            raise ReportError(f"an answer is malformed: {raw!r}")
        try:
            work_id = canonical(raw.get("work_id"), "an answer's work")
        except PlanError as error:
            raise ReportError(str(error)) from error
        asked_open_library = raw.get("open_library")
        return cls(
            work_id,
            raw["title"],
            _strings(raw.get("authors"), "an answer's authors"),
            HardcoverAnswer.from_json(raw.get("hardcover")),
            None if asked_open_library is None else OpenLibraryAnswer.from_json(asked_open_library),
        )


@dataclass(frozen=True)
class Correction:
    """One line of the operator's corrections file.

    Attributes:
        action: SET or REMOVE.
        work_id, series_id: The link.
        place: For SET, as written: "3", "2.5", "1-3" or "-" (in the series, place unknown).
        compilation: For SET: the volume holds several books (always so for a range).
    """

    action: str
    work_id: str
    series_id: str
    place: str = "-"
    compilation: bool = False

    def to_json(self) -> list[Any]:
        return [self.action, self.work_id, self.series_id, self.place, self.compilation]

    def line(self) -> str:
        if self.action == REMOVE:
            return f"{REMOVE} {self.work_id} {self.series_id}"
        extra = f" {COMPILATION}" if self.compilation and not _PLACE_RANGE.match(self.place) else ""
        return f"{SET} {self.work_id} {self.series_id} {self.place}{extra}"


@dataclass(frozen=True)
class Ruling:
    """One of the owner's rulings in the corrections file (ADR-110).

    A series is named by its row id or as ``hardcover:<id>`` (the row holding that Hardcover
    series id, its own or one a merge folded in); the second survives a merge.

    Attributes:
        kind: LINK_RULING, NAME_RULING, MERGE_RULING or NOT_A_SERIES_RULING.
        series: For a link, ``hardcover:<id>`` or ``-`` (a series Hardcover does not know);
            for a name or a "not a series", the row; for a merge, the row that is merged away.
        work_id: For a link, the work.
        place: For a link, as for a correction's `set`: "3", "2.5", "1-3" or "-".
        name: For a link, the series' name (used when its row is created); for a name, the
            owner's name for the row.
        into: For a merge, the row that stays.
    """

    kind: str
    series: str = NO_SERIES_ID
    work_id: str = ""
    place: str = "-"
    name: str = ""
    into: str = ""

    def to_json(self) -> list[str]:
        return [self.kind, self.series, self.work_id, self.place, self.name, self.into]

    def line(self) -> str:
        if self.kind == LINK_RULING:
            return f"{LINK_RULING} {self.work_id} {self.series} {self.place} {self.name}"
        if self.kind == NAME_RULING:
            return f"{NAME_RULING} {self.series} {self.name}"
        if self.kind == MERGE_RULING:
            return f"{MERGE_RULING} {self.series} {INTO} {self.into}"
        return f"{self.kind} {self.series}"  # not_a_series, restore


@dataclass(frozen=True)
class PlanInputs:
    """What was decided at dry-run time; recorded in the report and re-used by the apply.

    Attributes:
        answers: What the sources said, per work asked about.
        corrections: The operator's corrections.
        scope: LINKS (the backfill, with any corrections and rulings) or CORRECTIONS_ONLY.
        rulings: The owner's rulings, in the file's order.
    """

    answers: tuple[Answer, ...] = ()
    corrections: tuple[Correction, ...] = ()
    scope: str = LINKS
    rulings: tuple[Ruling, ...] = ()

    def to_json(self) -> dict[str, Any]:
        return {
            "scope": self.scope,
            "answers": [answer.to_json() for answer in sorted(self.answers, key=lambda a: a.work_id)],
            "corrections": [item.to_json() for item in self.corrections],
            "rulings": [item.to_json() for item in self.rulings],
        }


# --- the vote, from recorded answers (pure) -------------------------------------------------------


def hardcover_links_of(answer: HardcoverAnswer) -> list[SeriesLink] | None:
    """Hardcover's links of an accepted record, typed; None when there is no accepted record
    (no answer, which is not "in no series")."""
    if answer.status != FOUND or answer.series_links is None:
        return None
    return names.hardcover_links([dict(link) for link in answer.series_links])


def label_of(catalog: Catalog, work_id: str, hardcover: Sequence[SeriesLink] | None) -> list[SeriesLink]:
    """What the label of a work's title says; for a title that has none, what it said (ADR-129).

    A title loses its label only when every series it named is stored, at that place. Where the place is not
    Hardcover's word the link says so by its `source`: the label's (`title_label`), or the owner's, whose link
    stands in for the label of that series (`service.stood_in_by_operator`). Read back as the label's entries,
    they take its part in the comparison with Hardcover, with Open Library and in the vote. A link of
    Hardcover's needs no such trace: there the two agreed. A link the plan's own corrections add in this run is
    not read (`catalog` is the database as it was).

    Args:
        catalog: The database as the plan read it.
        work_id: The work.
        hardcover: Hardcover's links for it. An entry about one of Hardcover's series is given Hardcover's key,
            since the stored row can have the owner's name or have taken in others.
    """
    if label := names.label_links(catalog.works[work_id].title):
        return label
    kept = []
    for link in sorted(catalog.links.get(work_id, ()), key=lambda link: str(link.series_id)):
        row = catalog.rows.get(link.series_id)
        if row is None or row.not_a_series or link.position is None or link.source not in (TITLE_LABEL, OPERATOR):
            continue
        by_id = [h.key for h in hardcover or () if h.hardcover_series_id and row.holds(h.hardcover_series_id)]
        by_name = [h.key for h in hardcover or () if row.answers_to(h.key)]
        kept.append(
            SeriesLink(
                name=row.name,
                key=next(iter([*by_id, *by_name]), row.match_key),
                position=link.position,
                position_end=link.position_end,
                position_text=link.position_text,
                is_compilation=link.is_compilation,
                source=TITLE_LABEL,
            )
        )
    return kept


def subjects_missing(answer: Answer, label: Sequence[SeriesLink] | None = None) -> bool:
    """Whether the vote wants Open Library's subjects for this work and they were not read.

    Args:
        answer: The recorded answers.
        label: What the work's label says (`label_of`); None reads it from the title that was asked about.
    """
    found = answer.open_library
    if found is None or found.status != FOUND or found.subjects is not None:
        return False
    label = names.label_links(answer.title) if label is None else label
    return compare.subjects_wanted(label, hardcover_links_of(answer.hardcover), found.record) is not None


def open_library_is_final(answer: Answer, label: Sequence[SeriesLink] | None = None) -> bool:
    """Whether a disputed work's Open Library answer is one the next run will NOT ask again.

    The one rule for both of its users: the checkpoint reuses exactly these answers, and
    `before_a_full_run` calls a work "asked again" when its answer is not one of them. Not
    final: no answer; a failed one; one with a failed request among its requests (the work
    was read and its editions were not, say); one asked under another credit than Hardcover's
    record was found under; one whose subjects the vote now wants and were not read. Final
    all the same: "no record" and "refused", which are answers. `label` as for `subjects_missing`.
    """
    found = answer.open_library
    if found is None or found.failed_requests or found.status == FAILED:
        return False
    if found.asked_author != answer.hardcover.asked_author:
        return False
    return not subjects_missing(answer, label)


def series_plan(
    answer: Answer, label: Sequence[SeriesLink] | None = None
) -> tuple[compare.SeriesPlan, tuple[names.SeriesClaim, ...] | None]:
    """The links to store for one work, from its recorded answers: `two_phase._series_links`
    without its request. Open Library's opinion is read only when the label disagrees with
    Hardcover; a record whose wanted subjects were not read says nothing (not settled).
    `label` as for `subjects_missing`.

    Returns:
        The plan, and Open Library's claims as the vote read them (None: no answer).
    """
    label = names.label_links(answer.title) if label is None else label
    hardcover = hardcover_links_of(answer.hardcover)
    claims = None
    if compare.find_disputes(label, hardcover or []):
        found = answer.open_library
        if found is not None and found.status == FOUND:
            record: object = found.record
            subjects = None if found.subjects is None else list(found.subjects)
            if subjects is None and compare.subjects_wanted(label, hardcover, record) is not None:
                record = None
            claims = names.open_library_claims(record, subjects)
    return compare.plan_links(label, hardcover, claims, title=answer.title), claims


def is_disputed(label: Sequence[SeriesLink], hardcover: HardcoverAnswer) -> bool:
    """Whether what a work's label says (`label_of`) disagrees with Hardcover's links: the only
    works Open Library is asked about."""
    return bool(compare.find_disputes(label, hardcover_links_of(hardcover) or []))


def unread_series_marker(title: object) -> str | None:
    """What in a title looks like a series marker the label reader does not read (", Dowser
    #1", "(Lunar Chronicles Book 3)", "Saga, Vol. 2"), or None: no marker, or a label the
    reader DOES read. Report only: no link is ever planned from it."""
    if not isinstance(title, str) or len(title) > MAX_MARKER_TITLE_CHARS or names.label_links(title):
        return None
    collapsed = " ".join(title.split())
    for pattern in _UNREAD_MARKERS:
        if found := pattern.search(collapsed):
            return found.group(0).strip()
    return None


def unread_trailing_bracket(title: object) -> str | None:
    """The bracket a title ends in when it is NOT a series label the reader reads, or None.
    The title match and every search drop a trailing bracket (`record_guard`), so such a
    title is answered with the record of the title in front of it."""
    if not isinstance(title, str) or len(title) > MAX_MARKER_TITLE_CHARS or names.label_links(title):
        return None
    found = _TRAILING_BRACKET.search(" ".join(title.split()))
    return found.group(0).strip() if found else None


def _is_the_records_own_title(title: str, hardcover: HardcoverAnswer) -> bool:
    """Whether an accepted record's own title is the stored title IN FULL, bracket included
    (case, spacing and punctuation set aside)."""
    from agentic_librarian.pitches.title_match import fold_title

    if hardcover.status != FOUND or not hardcover.record_title.strip():
        return False
    return fold_title(hardcover.record_title) == fold_title(title) != ""


# --- the plan (pure) --------------------------------------------------------------------------------


@dataclass
class Plan:
    """Everything an apply does, in the order it does it, plus the reviewer's sections.

    Attributes:
        correction_steps: (token, operator's link or None) per correction that changes a row.
        writes: (work id, the writer's operations for it) in work order.
        tokens: Every operation's token.
        after: The catalog as the operations leave it (a second plan from it plans nothing).
        id_less_links: How many links the vote decided on that carry no Hardcover series id
            (a correction's removals left out): the links `before_a_full_run` is about.
        labels: What the label of each work the vote ruled on says (`label_of`).
    """

    inputs: PlanInputs
    correction_steps: list[tuple[Token, SeriesLink | None]] = field(default_factory=list)
    writes: list[tuple[str, list[service.Operation]]] = field(default_factory=list)
    tokens: list[Token] = field(default_factory=list)
    sections: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    report_only: dict[str, list[Any]] = field(default_factory=dict)
    by_class: dict[str, int] = field(default_factory=dict)
    measures: dict[str, Any] = field(default_factory=dict)
    after: Catalog | None = None
    id_less_links: int = 0
    labels: dict[str, list[SeriesLink]] = field(default_factory=dict)

    def operations(self) -> list[Token]:
        """Every operation as a tagged token, sorted: the reviewed set."""
        return sorted(self.tokens)

    def counts(self) -> dict[str, int]:
        tally = Counter(token[0] for token in self.tokens)
        return {name: tally.get(name, 0) for name in OPERATIONS}


def work_signature(work: WorkRow) -> str:
    """A work as the plan saw it: a new title or another Author credit changes it."""
    return f"{work.title}|{'; '.join(work.authors)}"


def series_signature(row: SeriesRow) -> str:
    """A series row as the plan saw it: a rename, a new key or an adoption changes it."""
    return f"{row.hardcover_series_id if row.hardcover_series_id is not None else '-'}|{row.match_key}|{row.name}"


def row_state(row: SeriesRow) -> str:
    """A series row in full, for a ruling's token: `series_signature`, its alias keys, the
    Hardcover ids and row ids merged into it, and the owner's marks. Any change to the row
    changes it."""
    return "|".join(
        (
            series_signature(row),
            ",".join(row.alias_keys) or "-",
            ",".join(str(number) for number in row.alias_hardcover_ids) or "-",
            ",".join(str(merged) for merged in row.merged_ids) or "-",
            "owner_named" if row.owner_named else "-",
            "not_a_series" if row.not_a_series else "-",
        )
    )


def _row_json(row: SeriesRow) -> dict[str, Any]:
    return {
        "series_id": str(row.id),
        "name": row.name,
        "match_key": row.match_key,
        "alias_keys": list(row.alias_keys),
        "hardcover_series_id": row.hardcover_series_id,
        "alias_hardcover_ids": list(row.alias_hardcover_ids),
    }


class _State:
    """The catalog as the plan's operations leave it, one work after another: what the
    writer would find if each work were written in turn."""

    def __init__(self, catalog: Catalog):
        self.work_keys = {work_id: service.author_keys(work.authors) for work_id, work in catalog.works.items()}
        self.held: dict[str, dict[UUID, LinkRow]] = {
            work_id: {link.series_id: link for link in links} for work_id, links in catalog.links.items()
        }
        self.members: dict[UUID, set[str]] = defaultdict(set)
        for work_id, links in self.held.items():
            for series_id in links:
                self.members[series_id].add(work_id)
        self.rows: dict[UUID, SeriesRow] = {}
        for row in catalog.series:
            self.rows[row.id] = replace(row, author_keys=self._authors(row.id))
        self.created: set[UUID] = set()
        self._by_key: dict[str, list[UUID]] | None = None
        # (work, row id as written) -> line, for every `remove` of the file: to say when the
        # links plan relinks a work to the row a removed row was merged into.
        self.file_removes: dict[tuple[str, UUID], str] = {}

    def set_row(self, row: SeriesRow) -> None:
        """Add a row, or replace one whose name, key or Hardcover id changed."""
        self.rows[row.id] = row
        self._by_key = None

    def answering(self, key: str) -> tuple[SeriesRow, ...]:
        """The rows that answer to a key (their own or an alias), as they now stand."""
        if self._by_key is None:
            index: dict[str, list[UUID]] = defaultdict(list)
            for row in self.rows.values():
                for name in dict.fromkeys((row.match_key, *row.alias_keys)):
                    index[name].append(row.id)
            self._by_key = index
        return tuple(self.rows[series_id] for series_id in self._by_key.get(key, ()))

    def _authors(self, series_id: UUID) -> frozenset[str]:
        keys: set[str] = set()
        for work_id in self.members.get(series_id, ()):
            keys |= self.work_keys.get(work_id, frozenset())
        return frozenset(keys)

    def links_of(self, work_id: str) -> dict[UUID, LinkRow]:
        return self.held.setdefault(work_id, {})

    def put(self, work_id: str, link: LinkRow) -> None:
        self.links_of(work_id)[link.series_id] = link
        self.members[link.series_id].add(work_id)
        self.rows[link.series_id] = replace(self.rows[link.series_id], author_keys=self._authors(link.series_id))

    def drop(self, work_id: str, series_id: UUID) -> None:
        del self.links_of(work_id)[series_id]
        self.members[series_id].discard(work_id)
        self.rows[series_id] = replace(self.rows[series_id], author_keys=self._authors(series_id))

    def remove_row(self, series_id: UUID) -> None:
        """A row a merge deletes; its links are already gone."""
        del self.rows[series_id]
        self.members.pop(series_id, None)
        self._by_key = None

    def catalog(self, works: Mapping[str, WorkRow]) -> Catalog:
        """The state as a catalog: what `load_catalog` would read once the plan is applied."""
        return Catalog(
            works,
            tuple(replace(row, author_keys=frozenset()) for row in self.rows.values()),
            {work_id: tuple(links.values()) for work_id, links in self.held.items() if links},
        )

    def new_ids(self, work_id: str) -> Callable[[], UUID]:
        """Ids for the series rows one work's plan creates: the same on every re-plan of the
        same state, and never one a row already has."""
        taken = set(self.rows)
        counter = iter(range(1_000_000))

        def new_id() -> UUID:
            while True:
                candidate = uuid5(_NEW_SERIES_NAMESPACE, f"{work_id}:{next(counter)}")
                if candidate not in taken:
                    taken.add(candidate)
                    return candidate

        return new_id


def _place_of(place: str, what: str) -> tuple[Decimal | None, Decimal | None, str | None]:
    """A place as written in the corrections file ("3", "2.5", "1-3" or "-"): the position,
    its end, and the text as written.

    Raises:
        PlanError: Not a place, out of range, or a range that does not end after it starts.
    """
    position = end = None
    written: str | None = None
    if found := _PLACE_RANGE.match(place):
        position, end = names.to_position(found[1]), names.to_position(found[2])
        written = place
    elif _PLACE_SINGLE.match(place):
        position = names.to_position(place)
        written = place
    elif place != "-":
        raise PlanError(f"{what}: the place must be a number, a range (1-3) or -")
    if written is not None and position is None:
        raise PlanError(f"{what}: the position is out of range")
    if _PLACE_RANGE.match(place) and (end is None or position is None or end <= position):
        raise PlanError(f"{what}: a range must end after it starts")
    return position, end, written


def _operator_link(row: SeriesRow, correction: Correction) -> SeriesLink:
    """The link a `set` correction writes."""
    position, end, written = _place_of(correction.place, f"correction {correction.line()!r}")
    return SeriesLink(
        name=row.name,
        key=row.match_key,
        position=position,
        position_end=end,
        position_text=written,
        is_compilation=correction.compilation or end is not None,
        source=OPERATOR,
        hardcover_series_id=row.hardcover_series_id,
    )


def _validate(catalog: Catalog, inputs: PlanInputs) -> None:
    if inputs.scope not in SCOPES:
        raise PlanError(f"unknown scope {inputs.scope!r}")
    if inputs.scope == CORRECTIONS_ONLY and inputs.answers:
        raise PlanError("a corrections-only plan carries no answers")
    if len({answer.work_id for answer in inputs.answers}) != len(inputs.answers):
        raise PlanError("a work has more than one recorded answer")
    rows = {row.id: row for row in catalog.series}
    seen: set[tuple[str, str]] = set()
    for correction in inputs.corrections:
        if correction.action not in (SET, REMOVE):
            raise PlanError(f"correction {correction.line()!r}: the action must be {SET} or {REMOVE}")
        if correction.work_id not in catalog.works:
            raise PlanError(f"correction {correction.line()!r}: no such work")
        found = _row_by_id(rows.values(), UUID(correction.series_id))
        if found is None:
            raise PlanError(f"correction {correction.line()!r}: no such series row")
        if correction.action == SET:
            _operator_link(found[0], correction)
        if (correction.work_id, correction.series_id) in seen:
            raise PlanError(f"correction {correction.line()!r}: this work and series are listed more than once")
        seen.add((correction.work_id, correction.series_id))
    _validate_rulings(catalog, inputs.rulings)


def _name_key(name: str, what: str) -> str:
    if len(name) > names.MAX_NAME_CHARS:
        raise PlanError(f"{what}: the name is longer than {names.MAX_NAME_CHARS} characters")
    key = names.series_key(name)
    if not key:
        raise PlanError(f"{what}: the name has no letter or digit")
    return key


def _validate_rulings(catalog: Catalog, rulings: Sequence[Ruling]) -> None:
    """What can be checked of the rulings without planning them: each line on its own, and
    lines that say the same thing twice. Which rows they name is checked as they are planned
    (a link may create the row a later name or merge names by its Hardcover id)."""
    seen: set[tuple[str, ...]] = set()
    for ruling in rulings:
        what = f"ruling {ruling.line()!r}"
        if ruling.kind not in RULING_KINDS:
            raise PlanError(f"{what}: the kind must be one of {', '.join(RULING_KINDS)}")
        if ruling.kind == LINK_RULING:
            if ruling.work_id not in catalog.works:
                raise PlanError(f"{what}: no such work")
            if not catalog.works[ruling.work_id].authors:
                raise PlanError(f"{what}: the work has no Author credit to tie a series to")
            _place_of(ruling.place, what)
            key = _name_key(ruling.name, what)
            # One work, one series: by its Hardcover id, or by its name when it has none.
            same = (ruling.kind, ruling.work_id, ruling.series if ruling.series != NO_SERIES_ID else f"-:{key}")
        elif ruling.kind == NAME_RULING:
            same = (ruling.kind, ruling.series)
            _name_key(ruling.name, what)
        elif ruling.kind == MERGE_RULING:
            if ruling.series == ruling.into:
                raise PlanError(f"{what}: a row cannot be merged into itself")
            same = (ruling.kind, ruling.series)
        else:
            same = (ruling.kind, ruling.series)
        if same in seen:
            raise PlanError(f"{what}: this is said more than once in the file")
        seen.add(same)
    # Merges that lead back to where they started ("A into B" and "B into A") contradict each
    # other. Lines naming one row two ways are caught as they are planned (`_plan_merge_ruling`).
    into = {ruling.series: ruling.into for ruling in rulings if ruling.kind == MERGE_RULING}
    for start in into:
        seen_refs, ref = {start}, into[start]
        while ref in into:
            if ref in seen_refs:
                raise PlanError(f"the merge lines from {start} lead back to {ref}: they contradict each other")
            seen_refs.add(ref)
            ref = into[ref]
        if ref == start:
            raise PlanError(f"the merge lines from {start} lead back to it: they contradict each other")


def _is_series(link: SeriesLink, row: SeriesRow) -> bool:
    """Whether a link from a source is to the series a stored row stands for: the same
    Hardcover id when both have one, else the row answers to the link's key."""
    if link.hardcover_series_id is not None and row.hardcover_series_id is not None:
        return row.holds(link.hardcover_series_id)
    return bool(link.key) and row.answers_to(link.key)


def _link_json(row: SeriesRow, link: LinkRow, operation: str, *, new_series: bool) -> dict[str, Any]:
    return {
        "series_id": str(row.id),
        "series": row.name,
        "hardcover_series_id": row.hardcover_series_id,
        "new_series": new_series,
        **link.to_json(),
        "operation": operation,
    }


def _place_text(link: SeriesLink) -> dict[str, Any]:
    return {
        "series": link.name,
        "hardcover_series_id": link.hardcover_series_id,
        "position": _decimal_text(link.position),
        "position_end": _decimal_text(link.position_end),
        "is_compilation": link.is_compilation,
    }


# (the line as written, the work, the row it reached): one per correction and `link` ruling.
_Said = tuple[str, str, UUID]


def _plan_corrections(
    state: _State, catalog: Catalog, inputs: PlanInputs, plan: Plan, operator_rows: set[UUID], said: list[_Said]
) -> dict[tuple[str, UUID], str]:
    """Plan the operator's corrections against the stored links. Returns the (work, series)
    pairs the file removes, each with its line: the links plan must not write them again, and
    a merge of the same file drops (does not move) a link onto a removed pair. Adds the rows a `set`
    links a work to to `operator_rows` (a "not a series" ruling of the same file refuses), and
    every line's link to `said` (`_one_line_per_link`)."""
    removed: dict[tuple[str, UUID], str] = {}
    section: list[dict[str, Any]] = []
    for correction in inputs.corrections:
        # A row a merge folded into another is named through the survivor (`merged_ids`).
        row, via_merge = _row_by_id(state.rows.values(), UUID(correction.series_id))
        series_id, work_id = row.id, correction.work_id
        if correction.action == REMOVE and via_merge:
            # "Not in A" says nothing about B: followed to the survivor, a standing removal
            # would delete the book's right link to B on the run after the merge, and keep the
            # sources from ever writing it again. It plans nothing and holds nothing back.
            section.append(
                {
                    "line": correction.line(),
                    "work_id": work_id,
                    "title": catalog.works[work_id].title,
                    "series_id": str(series_id),
                    "series": row.name,
                    "via_merged_row": correction.series_id,
                    "operation": "superseded_by_merge",
                    "note": (
                        f"This line names its row through an id a merge folded into series row {series_id} "
                        f"({row.name!r}); it plans nothing and holds nothing back. The sources may now link this "
                        f"book to that row. To keep it out, add `{REMOVE} {work_id} {series_id}`."
                    ),
                }
            )
            continue
        said.append((correction.line(), work_id, series_id))
        if correction.action == SET:
            if row.not_a_series:
                raise PlanError(f"correction {correction.line()!r}: the series row is ruled not a series")
            operator_rows.add(series_id)
        held = state.links_of(work_id).get(series_id)
        entry: dict[str, Any] = {
            "line": correction.line(),
            "work_id": work_id,
            "title": catalog.works[work_id].title,
            "authors": list(catalog.works[work_id].authors),
            "series_id": str(series_id),
            "series": row.name,
            "before": None if held is None else held.to_json(),
        }
        if via_merge:
            entry["via_merged_row"] = correction.series_id
        # A correction's token also carries the work as it was reviewed (title and Author
        # credits). The links plan has its recorded answer for that; a corrections-only plan
        # has nothing else that would notice the work is no longer the one the owner read about.
        signature, reviewed_work = series_signature(row), work_signature(catalog.works[work_id])
        if correction.action == REMOVE:
            removed[(work_id, series_id)] = correction.line()
            if held is None:
                section.append({**entry, "after": None, "operation": "removal_in_force"})
                continue
            token = (REMOVE_LINK, work_id, str(series_id), signature, held.signature(), reviewed_work)
            plan.correction_steps.append((token, None))
            plan.tokens.append(token)
            state.drop(work_id, series_id)
            section.append({**entry, "after": None, "operation": REMOVE_LINK})
            continue
        link = _operator_link(row, correction)
        wanted = LinkRow.of(series_id, link)
        if held == wanted:
            section.append({**entry, "after": wanted.to_json(), "operation": "already_in_force"})
            continue
        if held is None:
            token = (ADD_OPERATOR_LINK, work_id, str(series_id), signature, wanted.signature(), reviewed_work)
        else:
            token = (
                CORRECT_LINK,
                work_id,
                str(series_id),
                signature,
                held.signature(),
                wanted.signature(),
                reviewed_work,
            )
        plan.correction_steps.append((token, link))
        plan.tokens.append(token)
        state.put(work_id, wanted)
        section.append({**entry, "after": wanted.to_json(), "operation": token[0]})
    plan.sections["corrections"] = section
    return removed


def _row_by_id(rows: Iterable[SeriesRow], series_id: UUID) -> tuple[SeriesRow, bool] | None:
    """The row with this id, or the row a merge folded it into; and whether it was the merge."""
    rows = tuple(rows)
    for row in rows:
        if row.id == series_id:
            return row, False
    for row in sorted(rows, key=lambda row: str(row.id)):
        if series_id in row.merged_ids:
            return row, True
    return None


def _resolve(state: _State, ref: str, what: str) -> tuple[SeriesRow, bool]:
    """The row a ruling names, and whether it was reached THROUGH A MERGE: a row id or a
    Hardcover id that a merge folded into the row (`merged_ids`, `alias_hardcover_ids`)."""
    return _resolve_in(state.rows.values(), ref, what)


def _resolve_in(rows: Iterable[SeriesRow], ref: str, what: str) -> tuple[SeriesRow, bool]:
    rows = tuple(rows)
    if ref.startswith(HARDCOVER_REF):
        number = int(ref[len(HARDCOVER_REF) :])
        holder = sorted((row for row in rows if row.holds(number)), key=lambda row: str(row.id))
        if not holder:
            raise PlanError(f"{what}: no series row holds Hardcover id {number}")
        # From the merge's own record, not from which id the row carries now: a survivor with
        # no Hardcover id takes the merged row's as its own, and the line must not change
        # meaning on the run after the merge.
        return holder[0], number in holder[0].alias_hardcover_ids
    found = _row_by_id(rows, UUID(ref))
    if found is None:
        raise PlanError(f"{what}: no such series row")
    return found


def _one_row_before_the_run(catalog: Catalog, first: str, second: str) -> bool:
    """Whether two refs named one row in the catalog as this run found it: a merge between
    them was applied by an earlier run, not planned by this one."""
    try:
        return _resolve_in(catalog.series, first, "")[0].id == _resolve_in(catalog.series, second, "")[0].id
    except PlanError:
        return False


SUPERSEDED = (
    "names its row through an id a merge folded into another row; nothing is planned for it. To rule on the "
    "surviving row, name that row by its own id."
)


def _ruled_id(state: _State, work_id: str, key: str) -> UUID:
    """The id of a series row a `link` ruling creates: the same on every re-plan of the same
    state, and never one a row already has."""
    counter = 0
    while (candidate := uuid5(_NEW_SERIES_NAMESPACE, f"ruling:{work_id}:{key}:{counter}")) in state.rows:
        counter += 1
    return candidate


def _plan_link_ruling(
    state: _State, catalog: Catalog, ruling: Ruling, plan: Plan, operator_rows: set[UUID], said: list[_Said]
) -> dict[str, Any]:
    """The work is in this series at this place, as the owner's link (case 1 of ADR-110).
    The row is found as the writer finds it (by Hardcover id; with none, by name among the
    author's books); when there is none the ruling creates it under the owner's name."""
    what = f"ruling {ruling.line()!r}"
    work_id, work = ruling.work_id, catalog.works[ruling.work_id]
    key = _name_key(ruling.name, what)
    hardcover_id = None if ruling.series == NO_SERIES_ID else int(ruling.series[len(HARDCOVER_REF) :])
    asked = SeriesLink(name=ruling.name, key=key, hardcover_series_id=hardcover_id)
    rows = tuple(state.rows.values())
    if hardcover_id is not None:
        row = next((r for r in sorted(rows, key=lambda r: str(r.id)) if r.holds(hardcover_id)), None)
    else:
        row = service.row_of([r for r in rows if not r.not_a_series], asked, state.work_keys[work_id])
    # Only the row the ruling resolves to can refuse it: a dismissal never blocks a link to
    # another row (the review of PR #329).
    if row is not None and row.not_a_series:
        raise PlanError(f"{what}: series row {row.id} ({row.name!r}) is ruled not a series; restore it first")
    via_merge = row is not None and hardcover_id is not None and hardcover_id in row.alias_hardcover_ids
    new_series = row is None
    if row is None:
        row = SeriesRow(
            _ruled_id(state, work_id, key), ruling.name, key, (), hardcover_id, frozenset(), owner_named=True
        )
        state.set_row(row)
        state.created.add(row.id)
        token = (CREATE_RULED_SERIES, str(row.id), series_signature(row))
        plan.correction_steps.append((token, row))
        plan.tokens.append(token)
    position, end, written = _place_of(ruling.place, what)
    link = SeriesLink(
        name=row.name,
        key=row.match_key,
        position=position,
        position_end=end,
        position_text=written,
        is_compilation=end is not None,
        source=OPERATOR,
        hardcover_series_id=row.hardcover_series_id,
    )
    wanted = LinkRow.of(row.id, link)
    held = state.links_of(work_id).get(row.id)
    entry: dict[str, Any] = {
        "line": ruling.line(),
        "kind": ruling.kind,
        "work_id": work_id,
        "title": work.title,
        "authors": list(work.authors),
        "series_id": str(row.id),
        "series": row.name,
        "hardcover_series_id": row.hardcover_series_id,
        "name_in_file": ruling.name,
        "new_series": new_series,
        "before": None if held is None else held.to_json(),
        "after": wanted.to_json(),
        "via_merged_id": via_merge,
    }
    if via_merge:
        entry["note"] = (
            f"Hardcover id {hardcover_id} was merged into this row; the link goes to the surviving row "
            f"{row.id} ({row.name!r})."
        )
    operator_rows.add(row.id)
    said.append((ruling.line(), work_id, row.id))
    if held == wanted:
        return {**entry, "operation": "already_in_force"}
    signature, reviewed_work = series_signature(row), work_signature(work)
    if held is None:
        token = (ADD_OPERATOR_LINK, work_id, str(row.id), signature, wanted.signature(), reviewed_work)
    else:
        token = (CORRECT_LINK, work_id, str(row.id), signature, held.signature(), wanted.signature(), reviewed_work)
    plan.correction_steps.append((token, link))
    plan.tokens.append(token)
    state.put(work_id, wanted)
    return {**entry, "operation": token[0]}


def _plan_name_ruling(state: _State, ruling: Ruling, plan: Plan) -> dict[str, Any]:
    """The owner's name for a row (case 2): name and key change, the old key becomes an
    alias, the Hardcover id stays, and the row is marked as named by the owner so an adoption
    never renames it back."""
    what = f"ruling {ruling.line()!r}"
    row, via_merge = _resolve(state, ruling.series, what)
    if via_merge:
        return _superseded(ruling, row)
    key = _name_key(ruling.name, what)
    clash = sorted(
        (
            other
            for other in state.rows.values()
            if other.id != row.id and other.answers_to(key) and other.author_keys & row.author_keys
        ),
        key=lambda other: str(other.id),
    )
    if clash:
        raise PlanError(
            f"{what}: series row {clash[0].id} ({clash[0].name!r}) of the same author already answers to that "
            "name; two rows of one series are joined with a merge line, not named alike"
        )
    aliases = (
        row.alias_keys
        if key == row.match_key
        else tuple(dict.fromkeys(k for k in (*row.alias_keys, row.match_key) if k != key))
    )
    named = replace(row, name=ruling.name, match_key=key, alias_keys=aliases, owner_named=True)

    def shown(r: SeriesRow) -> dict[str, Any]:
        return {
            "name": r.name,
            "match_key": r.match_key,
            "alias_keys": list(r.alias_keys),
            "owner_named": r.owner_named,
        }

    entry = {"line": ruling.line(), "kind": ruling.kind, "series_id": str(row.id), "before": shown(row)}
    if named == row:
        return {**entry, "after": shown(row), "operation": "already_in_force"}
    token = (NAME_SERIES, str(row.id), row_state(row), row_state(named))
    plan.correction_steps.append((token, (row, named)))
    plan.tokens.append(token)
    state.set_row(named)
    return {**entry, "after": shown(named), "operation": NAME_SERIES}


def _superseded(ruling: Ruling, row: SeriesRow) -> dict[str, Any]:
    return {
        "line": ruling.line(),
        "kind": ruling.kind,
        "series_id": str(row.id),
        "series": row.name,
        "operation": "superseded_by_merge",
        "note": f"This line {SUPERSEDED}",
    }


def _place(link: LinkRow) -> service.LinkPlace:
    return service.LinkPlace(link.position, link.position_end, link.is_compilation, link.source, link.agreed_with)


def _plan_merge_ruling(
    state: _State,
    catalog: Catalog,
    ruling: Ruling,
    plan: Plan,
    blocked: list[dict[str, Any]],
    removed: Mapping[tuple[str, UUID], str] | None = None,
) -> dict[str, Any]:
    """Two rows that are one series (case 3). Every link of the merged row moves to the row
    that stays; where a work is in both at the same place one link is kept (the stronger, as
    the works merge decides: `series_link_merge.merge_operation`); at different places the
    merge is not planned at all. The merged row's keys and Hardcover ids become the
    survivor's aliases (its Hardcover id becomes the survivor's own when the survivor has
    none), and the merged row is deleted."""
    what = f"ruling {ruling.line()!r}"
    survivor, survivor_via_merge = _resolve(state, ruling.into, what)
    loser, loser_via_merge = _resolve(state, ruling.series, what)
    entry: dict[str, Any] = {"line": ruling.line(), "kind": ruling.kind, "survivor_id": str(survivor.id)}
    if loser.id == survivor.id and (loser_via_merge or survivor_via_merge):
        # Both name one live row. If an EARLIER run's merges made them one, the line is in
        # force (in a chain "A into B", "B into C", once applied both lines reach C). If this
        # run's own merges did, two lines of the file contradict each other.
        if _one_row_before_the_run(catalog, ruling.series, ruling.into):
            return {**entry, "operation": "merge_in_force"}
        raise PlanError(
            f"{what}: another merge line of this file already folds one of these rows into the other; two merge "
            "lines contradict each other"
        )
    if survivor_via_merge:
        # "merge X into Y" where Y was itself merged away: the file contradicts itself (a
        # merge each way), or names the surviving row by an id that is no longer its own.
        raise PlanError(
            f"{what}: the row to keep is named through an id a merge folded into series row {survivor.id} "
            f"({survivor.name!r}); two merge lines contradict each other, or the line must name that row by its "
            "own id"
        )
    if loser.id == survivor.id:
        raise PlanError(f"{what}: a row cannot be merged into itself")
    entry["merged"] = _row_json(loser)
    reasons = [f"series row {r.id} ({r.name!r}) is ruled not a series" for r in (loser, survivor) if r.not_a_series]
    conflicts = []
    for work_id in sorted(state.members.get(loser.id, ())):
        mine, theirs = state.links_of(work_id)[loser.id], state.links_of(work_id).get(survivor.id)
        if theirs is not None and _place(theirs).contradicts(_place(mine)):
            conflicts.append(
                {
                    "work_id": work_id,
                    "title": catalog.works[work_id].title if work_id in catalog.works else None,
                    "merged_link": mine.to_json(),
                    "surviving_link": theirs.to_json(),
                }
            )
    if conflicts:
        reasons.append(
            "a work is at different positions of the two rows (or a compilation in one and a single volume in the "
            "other): two volumes are two books, so nothing says which link is right"
        )
    shared = state.members.get(loser.id, set()) & state.members.get(survivor.id, set())
    if loser.hardcover_series_id is not None and survivor.hardcover_series_id is not None and shared:
        reasons.append(
            f"both rows carry Hardcover ids and share {len(shared)} work(s): that is how Hardcover lists an umbrella "
            "series and its arc (a saga and one of its trilogies), which are two series"
        )
    if reasons:
        blocked.append({"line": ruling.line(), "reason": "; ".join(reasons), "conflicts": conflicts})
        return {**entry, "operation": "merge_blocked"}

    moved: list[dict[str, Any]] = []
    loser_id, survivor_id = str(loser.id), str(survivor.id)
    for work_id in sorted(state.members.get(loser.id, ())):
        mine, theirs = state.links_of(work_id)[loser.id], state.links_of(work_id).get(survivor.id)
        removed_by = (removed or {}).get((work_id, survivor.id))
        if removed_by is not None and theirs is None:
            # The file removes this work from the row kept: an explicit removal from a live row
            # wins over the merge, which would otherwise move the link back in (and the next
            # run would plan the removal again).
            token: Token = (MERGE_DROP_LINK, work_id, loser_id, survivor_id, mine.signature(), REMOVED_BY_FILE)
            plan.correction_steps.append((token, None))
            plan.tokens.append(token)
            state.drop(work_id, loser.id)
            moved.append(
                {
                    "work_id": work_id,
                    "title": catalog.works[work_id].title if work_id in catalog.works else None,
                    "operation": series_link_merge.DROP,
                    "merged_link": mine.to_json(),
                    "surviving_link": None,
                    "dropped_by": removed_by,
                }
            )
            continue
        operation = series_link_merge.merge_operation(None if theirs is None else _place(theirs), _place(mine))
        if operation == series_link_merge.MOVE:
            token = (MERGE_MOVE_LINK, work_id, loser_id, survivor_id, mine.signature())
        elif operation == series_link_merge.DROP:
            token = (MERGE_DROP_LINK, work_id, loser_id, survivor_id, mine.signature(), theirs.signature())
        else:
            token = (MERGE_REPLACE_LINK, work_id, loser_id, survivor_id, mine.signature(), theirs.signature())
        plan.correction_steps.append((token, None))
        plan.tokens.append(token)
        state.drop(work_id, loser.id)
        if operation != series_link_merge.DROP:
            if theirs is not None:
                state.drop(work_id, survivor.id)
            state.put(work_id, replace(mine, series_id=survivor.id))
        moved.append(
            {
                "work_id": work_id,
                "title": catalog.works[work_id].title if work_id in catalog.works else None,
                "operation": operation,
                "merged_link": mine.to_json(),
                "surviving_link": None if theirs is None else theirs.to_json(),
            }
        )
    current = state.rows[survivor.id]
    taken = (loser.hardcover_series_id,) if loser.hardcover_series_id is not None else ()
    hardcover_id = current.hardcover_series_id if current.hardcover_series_id is not None else next(iter(taken), None)
    # Every Hardcover id a merge brought in is recorded as an alias, the one a survivor with
    # none took as its own included: a line naming that id then reaches the row "through a
    # merge" on every run (`_resolve`), not only until the merge is applied.
    alias_ids = (*current.alias_hardcover_ids, *taken, *loser.alias_hardcover_ids)
    after = replace(
        current,
        hardcover_series_id=hardcover_id,
        alias_keys=tuple(
            dict.fromkeys(
                k for k in (*current.alias_keys, loser.match_key, *loser.alias_keys) if k != current.match_key
            )
        ),
        alias_hardcover_ids=tuple(dict.fromkeys(alias_ids)),
        merged_ids=tuple(dict.fromkeys((*current.merged_ids, loser.id, *loser.merged_ids))),
    )
    token = (MERGE_SERIES, loser_id, row_state(loser), survivor_id, row_state(survivor), row_state(after))
    plan.correction_steps.append((token, (loser, current, after)))
    plan.tokens.append(token)
    state.remove_row(loser.id)
    state.set_row(after)
    return {
        **entry,
        "survivor_before": _row_json(survivor),
        "survivor_after": _row_json(after),
        "links": moved,
        "operation": MERGE_SERIES,
    }


def _plan_restore_ruling(state: _State, ruling: Ruling, plan: Plan, restored: set[UUID]) -> dict[str, Any]:
    """The undo of "not a series": the mark is cleared. The links the dismissal removed are
    not put back by this ruling (the dismissal's report holds them); the next links dry run
    plans the sources' links to the row again, and a `set` puts back an operator's link."""
    row, via_merge = _resolve(state, ruling.series, f"ruling {ruling.line()!r}")
    if via_merge:
        return _superseded(ruling, row)
    restored.add(row.id)
    entry = {"line": ruling.line(), "kind": ruling.kind, "series": _row_json(row)}
    if not row.not_a_series:
        return {**entry, "operation": "already_in_force"}
    token = (RESTORE_SERIES, str(row.id), row_state(row))
    plan.correction_steps.append((token, None))
    plan.tokens.append(token)
    state.set_row(replace(row, not_a_series=False))
    return {**entry, "operation": RESTORE_SERIES}


def _plan_not_a_series_ruling(
    state: _State, catalog: Catalog, ruling: Ruling, plan: Plan, operator_rows: set[UUID], restored: set[UUID]
) -> dict[str, Any]:
    """A row that is not a series for this catalog (case 4): every link to it is deleted and
    the row is marked. The row itself stays, so its Hardcover ids and names are recognised
    and every writer holds back a link to it (`service.ruled_out_row`)."""
    what = f"ruling {ruling.line()!r}"
    row, via_merge = _resolve(state, ruling.series, what)
    if via_merge:
        return _superseded(ruling, row)
    # Through the file's own merges: a link to a row this file then merges into this one is
    # a link to this one by the time the dismissal runs.
    linked = {found[0].id for series_id in operator_rows if (found := _row_by_id(state.rows.values(), series_id))}
    if row.id in linked:
        raise PlanError(
            f"{what}: the same file links a work to series row {row.id} ({row.name!r}) and rules it not a series"
        )
    if row.id in restored:
        raise PlanError(f"{what}: the same file restores series row {row.id} ({row.name!r}); keep one of the two")
    removed = []
    for work_id in sorted(state.members.get(row.id, ())):
        link = state.links_of(work_id)[row.id]
        token: Token = (UNLINK_NOT_A_SERIES, work_id, str(row.id), series_signature(row), link.signature())
        plan.correction_steps.append((token, None))
        plan.tokens.append(token)
        state.drop(work_id, row.id)
        title = catalog.works[work_id].title if work_id in catalog.works else None
        removed.append({"work_id": work_id, "title": title, **link.to_json()})
    entry = {
        "line": ruling.line(),
        "kind": ruling.kind,
        "series": _row_json(row),
        "links_removed": removed,
        "related_rows": [
            {"series_id": str(other.id), "name": other.name, "hardcover_series_id": other.hardcover_series_id}
            for other in sorted(state.rows.values(), key=lambda other: str(other.id))
            if other.id != row.id
            and (other.match_key == row.match_key or service.same_plain_name(other.name, row.name))
        ],
        "holds_back": _what_a_dismissal_holds_back(row),
    }
    if row.not_a_series:
        return {**entry, "operation": UNLINK_NOT_A_SERIES if removed else "already_in_force"}
    token = (NOT_A_SERIES, str(row.id), row_state(row))
    plan.correction_steps.append((token, None))
    plan.tokens.append(token)
    state.set_row(replace(state.rows[row.id], not_a_series=True))
    return {**entry, "operation": NOT_A_SERIES}


def _what_a_dismissal_holds_back(row: SeriesRow) -> str:
    """One sentence for the report: `service.ruled_out_row` in words, for this row."""
    ids = list(dict.fromkeys(n for n in (row.hardcover_series_id, *row.alias_hardcover_ids) if n is not None))
    if ids:
        listed = ", ".join(str(number) for number in ids)
        return (
            f"From now on a link carrying Hardcover series id{'s' if len(ids) > 1 else ''} {listed} is held back; "
            "nothing is held back by name."
        )
    return (
        f"From now on a link named {row.name!r} (case and spacing ignored), from any author's book, is held back, "
        "unless it would join a live row of that name of the book's author (for a Hardcover link, a row without a "
        "Hardcover id of its own)."
    )


def _plan_rulings(
    state: _State,
    catalog: Catalog,
    inputs: PlanInputs,
    plan: Plan,
    operator_rows: set[UUID],
    said: list[_Said],
    removed: Mapping[tuple[str, UUID], str],
) -> list[dict[str, Any]]:
    """Plan the owner's rulings, after the corrections and before any source's link: kind by
    kind (links, names, merges, "not a series"), each kind in the file's order. Returns the
    merges that were not planned (`merges_blocked`)."""
    blocked: list[dict[str, Any]] = []
    section: list[dict[str, Any]] = []
    restored: set[UUID] = set()
    for kind in RULING_KINDS:
        of_kind = [r for r in inputs.rulings if r.kind == kind]
        if kind == MERGE_RULING:
            of_kind = _merge_order(state, of_kind)
        for ruling in of_kind:
            if kind == RESTORE_RULING:
                section.append(_plan_restore_ruling(state, ruling, plan, restored))
            elif kind == LINK_RULING:
                section.append(_plan_link_ruling(state, catalog, ruling, plan, operator_rows, said))
            elif kind == NAME_RULING:
                section.append(_plan_name_ruling(state, ruling, plan))
            elif kind == MERGE_RULING:
                section.append(_plan_merge_ruling(state, catalog, ruling, plan, blocked, removed))
            else:
                section.append(_plan_not_a_series_ruling(state, catalog, ruling, plan, operator_rows, restored))
    plan.sections["rulings"] = section
    return blocked


def _merge_order(state: _State, merges: Sequence[Ruling]) -> list[Ruling]:
    """The merge lines in the order a chain needs: a line waits while another pending line
    keeps the row it merges away (so "B into C" written above "A into B" runs after it, and a
    chain may be listed in any order); otherwise the file's order. A line that cannot be
    resolved yet keeps its place (it refuses as it is planned), and lines that wait on each
    other (merges each way) run in the file's order, where they refuse as contradicting."""

    def rows_of(ruling: Ruling) -> tuple[UUID, UUID] | None:
        try:
            return _resolve(state, ruling.series, "")[0].id, _resolve(state, ruling.into, "")[0].id
        except PlanError:
            return None

    pending = [(ruling, rows_of(ruling)) for ruling in merges]
    ordered: list[Ruling] = []
    while pending:
        kept = {pair[1] for _ruling, pair in pending if pair is not None and pair[0] != pair[1]}
        ready = next((i for i, (_ruling, pair) in enumerate(pending) if pair is None or pair[0] not in kept), 0)
        ordered.append(pending.pop(ready)[0])
    return ordered


def _one_line_per_link(state: _State, said: Sequence[_Said]) -> None:
    """Refuse a file with two lines about one work's link to one row, compared by the row
    each line reaches once the file's merges are planned (not by the refs as written). A line
    naming a merged row and another naming its survivor are two words on one link: each run
    would plan one then the other (add then remove, correct to 1 then to 3), never settling.

    Raises:
        PlanError: Naming both lines.
    """
    seen: dict[tuple[str, UUID], str] = {}
    for line, work_id, series_id in said:
        if line.startswith(f"{REMOVE} ") and series_id not in state.rows:
            # A removal from a row this file merges away: on the next run it is superseded and
            # says nothing about the row kept, so it is no second word on that row's link. (The
            # runbook's remedy, `remove W A` + `remove W B` + `merge A into B`, in one file.)
            continue
        found = _row_by_id(state.rows.values(), series_id)
        row = found[0] if found is not None else None
        target = (work_id, row.id if row is not None else series_id)
        if target in seen:
            name = f" ({row.name!r})" if row is not None else ""
            raise PlanError(
                f"the lines {seen[target]!r} and {line!r} are both about work {work_id} in series row {target[1]}"
                f"{name} (one may name it through a merge): more than one line for one link is refused, even when the lines agree; keep one"
            )
        seen[target] = line


def _note_check(note: NoteSeries, links: Sequence[SeriesLink]) -> str:
    """How a style-scout note's series compares with the planned links (a cross-check)."""
    if note.series is None:
        return "says_standalone" if links else "agrees"
    key = names.series_key(note.series)
    same = [link for link in links if link.key == key]
    if not same:
        return "says_otherwise"
    if note.position is None or any(link.position is None or link.position == note.position for link in same):
        return "agrees"
    return "position_differs"


def _open_library_state(answer: Answer) -> str:
    """Why a dispute was not settled, for the report."""
    found = answer.open_library
    if found is None:
        return "not_asked"
    if found.status == FOUND and found.failed_requests:
        return FAILED
    return found.status


def _ruling_json(
    work_id: str, answer: Answer, ruling: compare.Ruling, claims: Sequence[names.SeriesClaim] | None
) -> dict[str, Any]:
    return {
        "work_id": work_id,
        "title": answer.title,
        "kind": ruling.dispute.kind,
        "label": _place_text(ruling.dispute.label),
        "hardcover": [_place_text(link) for link in ruling.dispute.hardcover],
        "open_library": _open_library_state(answer),
        "open_library_claims": None
        if claims is None
        else [{"key": claim.key, "position": _decimal_text(claim.position)} for claim in claims],
        "outcome": ruling.outcome,
    }


def _work_class(answer: Answer, plan: compare.SeriesPlan, hardcover: list[SeriesLink] | None, labelled: bool) -> str:
    if answer.hardcover.status == FAILED:
        return HARDCOVER_FAILED
    if hardcover:
        return DISPUTED if plan.rulings else HARDCOVER_LINKS
    if labelled:
        return LABEL_ONLY
    return NO_SERIES_KNOWN if answer.hardcover.status == FOUND else NOT_FOUND_NO_LABEL


@dataclass
class _WorkPlan:
    """One work the links plan decided something for, while the writer's rounds run.

    Attributes:
        decided: The links the vote decided on (`series_plan`).
        before: The work's stored links as this run found them (after any correction).
        suppressed: Decided links the corrections file removes, with the row it names.
        entries: The reviewer's entry per decided link, by the link's index in `decided`,
            filled in as the rounds run (`listed` gives them in the decided order).
        shown: The series rows already listed for the work.
        wrote: Whether any operation was planned for the work.
    """

    work_id: str
    work: WorkRow
    answer: Answer
    klass: str
    decided: compare.SeriesPlan
    before: dict[UUID, LinkRow]
    suppressed: dict[SeriesLink, SeriesRow]
    entries: dict[int, dict[str, Any]] = field(default_factory=dict)
    shown: set[UUID] = field(default_factory=set)
    wrote: bool = False

    @property
    def listed(self) -> list[dict[str, Any]]:
        return [self.entries[index] for index in sorted(self.entries)]


def _plan_writes_for(
    state: _State,
    plan: Plan,
    sections: dict[str, list[dict[str, Any]]],
    report_only: dict[str, list[Any]],
    removed: Mapping[tuple[str, UUID], str],
    item: _WorkPlan,
    in_round: Sequence[SeriesLink],
    *,
    only: SeriesRow | None = None,
) -> None:
    """One step of the writer's plan for one work: `in_round`, some of its decided links
    (all those that carry a Hardcover series id, or one that does not). Plans them with
    `service.plan_writes` against the rows as they now stand, applies the operations to the
    state, records their tokens, and lists each link for the reviewer.

    Args:
        only: For an id-less link, the one row of its key the caller decided it belongs to:
            the writer is shown no other row that answers to that key.
    """
    work_id, work_keys = item.work_id, state.work_keys[item.work_id]
    ref = {"work_id": work_id, "title": item.work.title}
    if not in_round:
        return
    with_id = in_round[0].hardcover_series_id is not None
    wanted = [link for link in in_round if link not in item.suppressed]
    # An id-less link whose series the work is ALREADY linked to (a row that answers to its
    # key) is satisfied, whichever row the writer's rule would pick today. The writer picks
    # among the rows of that key by who else is linked to them, which changes as other works
    # are linked; without this, a later dry run could link one work to a second row of the
    # same series. Two rows of one key and one author are for the series merge to join.
    held_by_key: dict[SeriesLink, SeriesRow] = {}
    if not with_id:
        for link in wanted:
            for series_id in sorted(state.links_of(work_id), key=str):
                if state.rows[series_id].answers_to(link.key):
                    held_by_key[link] = state.rows[series_id]
                    break
        wanted = [link for link in wanted if link not in held_by_key]

    def visible() -> tuple[SeriesRow, ...]:
        # With `only`, the writer is shown no other LIVE row of the link's key; dismissed rows
        # stay in view, so it decides about them exactly as the live path does, and the
        # reviewer's listing below asks the same rows (the review of PR #329).
        rows = tuple(state.rows.values())
        if only is None:
            return rows
        others = {row.id for link in in_round for row in state.answering(link.key) if not row.not_a_series}
        return tuple(row for row in rows if row.id not in others - {only.id})

    def writes(links: Sequence[SeriesLink]) -> list[service.Operation]:
        rows = visible()
        seen = service.Catalog(
            work_author_keys=work_keys,
            series=rows,
            links=tuple(link.stored() for link in state.links_of(work_id).values()),
        )
        return service.plan_writes(seen, links, new_id=state.new_ids(work_id))

    # Asked of the rows the writer is shown, before its operations: what the report lists as
    # held back is what the writer leaves out.
    ruled_out = {
        link: row for link in in_round if (row := service.ruled_out_row(visible(), link, work_keys)) is not None
    }
    operations = writes(wanted)
    again = {
        op.link: state.rows[op.series_id]
        for op in operations
        if isinstance(op, AddLink | service.UpgradeLink) and (work_id, op.series_id) in removed
    }
    if again:
        item.suppressed.update(again)
        wanted = [link for link in wanted if link not in item.suppressed]
        operations = writes(wanted)

    done: dict[UUID, str] = {}
    relinked: dict[UUID, dict[str, Any]] = {}
    for op in operations:
        if isinstance(op, CreateSeries):
            row = SeriesRow(op.series_id, op.name, op.match_key, (), op.hardcover_series_id, frozenset())
            state.set_row(row)
            state.created.add(op.series_id)
            plan.tokens.append(
                (
                    CREATE_SERIES,
                    str(op.series_id),
                    series_signature(row),
                    "-" if op.main_books_count is None else str(op.main_books_count),
                )
            )
            sections["series_created"].append(
                {
                    "series_id": str(op.series_id),
                    "name": op.name,
                    "match_key": op.match_key,
                    "hardcover_series_id": op.hardcover_series_id,
                    "main_books_count": op.main_books_count,
                    "first_work": ref,
                }
            )
        elif isinstance(op, AdoptSeries):
            old = state.rows[op.series_id]
            row = replace(
                old,
                hardcover_series_id=op.hardcover_series_id,
                name=op.name,
                match_key=op.match_key,
                alias_keys=op.alias_keys,
            )
            state.set_row(row)
            plan.tokens.append(
                (
                    ADOPT_SERIES,
                    str(op.series_id),
                    series_signature(old),
                    series_signature(row),
                    ",".join(op.alias_keys),
                    "-" if op.main_books_count is None else str(op.main_books_count),
                )
            )
            sections["series_adopted"].append(
                {
                    "series_id": str(op.series_id),
                    "was": {"name": old.name, "match_key": old.match_key, "alias_keys": list(old.alias_keys)},
                    "becomes": {
                        "name": op.name,
                        "match_key": op.match_key,
                        "alias_keys": list(op.alias_keys),
                        "hardcover_series_id": op.hardcover_series_id,
                        "main_books_count": op.main_books_count,
                    },
                    "by_work": ref,
                }
            )
        elif isinstance(op, AddLink):
            link = LinkRow.of(op.series_id, op.link)
            state.put(work_id, link)
            done[op.series_id] = LINK
            if (relink := _relinked_after_merge(state, work_id, state.rows[op.series_id], op.link)) is not None:
                relinked[op.series_id] = relink
                report_only["relinked_after_merge"].append({**ref, **relink})
            plan.tokens.append(
                (LINK, work_id, str(op.series_id), series_signature(state.rows[op.series_id]), link.signature())
            )
        else:
            old_link = state.links_of(work_id)[op.series_id]
            link = replace(LinkRow.of(op.series_id, op.link), agreed_with=old_link.agreed_with)
            state.put(work_id, link)
            done[op.series_id] = UPGRADE_LINK
            plan.tokens.append(
                (
                    UPGRADE_LINK,
                    work_id,
                    str(op.series_id),
                    series_signature(state.rows[op.series_id]),
                    old_link.signature(),
                    link.signature(),
                )
            )
    if operations:
        plan.writes.append((work_id, operations))
        item.wrote = True

    # The reviewer's view: every link of the round, the row it belongs to as the rows stand
    # right after the round's operations, and what becomes of it.
    rows_now = tuple(state.rows.values())
    for link in in_round:
        held_back = None if link in item.suppressed else ruled_out.get(link)
        if held_back is not None:
            # The writer planned nothing for it (`service.plan_writes`): the owner's ruling.
            report_only["held_back_not_a_series"].append(
                {**ref, "series_id": str(held_back.id), "series": held_back.name}
            )
            item.entries[item.decided.links.index(link)] = _link_json(
                held_back, LinkRow.of(held_back.id, link), NOT_A_SERIES, new_series=False
            )
            continue
        row = item.suppressed.get(link) or held_by_key.get(link) or only or service.row_of(rows_now, link, work_keys)
        if row is None:
            continue
        planned = LinkRow.of(row.id, link)
        if link in item.suppressed:
            operation = "suppressed_by_correction"
            report_only["suppressed_by_correction"].append(
                {**ref, "series_id": str(row.id), "series": row.name, "label": link.name}
            )
        elif row.id in item.shown:
            operation = "same_series_as_another_link"
        elif row.id in done:
            operation = done[row.id]
            planned = state.links_of(work_id)[row.id]
            if planned.position is None:
                report_only["links_without_position"].append({**ref, "series_id": str(row.id), "series": row.name})
            if planned.is_compilation:
                report_only["compilations"].append(
                    {**ref, "series_id": str(row.id), "series": row.name, **planned.to_json()}
                )
        else:
            stored = item.before.get(row.id) or state.links_of(work_id).get(row.id)
            if stored is not None and stored.place != planned.place:
                operation = "stored_differs"
                report_only["stored_link_differs"].append(
                    {
                        **ref,
                        "series_id": str(row.id),
                        "series": row.name,
                        "stored": stored.to_json(),
                        "sources_say": planned.to_json(),
                    }
                )
            else:
                operation = "already_stored"
        item.shown.add(row.id)
        item.entries[item.decided.links.index(link)] = _link_json(
            row, planned, operation, new_series=row.id in state.created
        )
        if operation == LINK and row.id in relinked:
            item.entries[item.decided.links.index(link)]["note"] = relinked[row.id]["note"]


def _ruled_series_hardcover_knows(
    state: _State, inputs: PlanInputs, answers: Mapping[str, Answer], said: Sequence[_Said]
) -> list[dict[str, Any]]:
    """The warning for an id-less `link` line: the row it names has no Hardcover id, and the
    work's recorded Hardcover answer names a series the file does not link the work to. Only
    a run with answers can say it; a corrections-only run asks no source."""
    warnings = []
    for ruling in inputs.rulings:
        if ruling.kind != LINK_RULING or ruling.series != NO_SERIES_ID or ruling.work_id not in answers:
            continue
        line = ruling.line()
        ruled = next((series_id for said_line, _work, series_id in said if said_line == line), None)
        row = state.rows.get(ruled) if ruled is not None else None
        if row is None or row.hardcover_series_id is not None:
            continue
        linked = [
            state.rows[series_id]
            for _line, work, series_id in said
            if work == ruling.work_id and series_id in state.rows
        ]
        for link in hardcover_links_of(answers[ruling.work_id].hardcover) or []:
            number = link.hardcover_series_id
            if number is None or any(r.holds(number) for r in linked):
                continue
            warnings.append(
                {
                    "line": line,
                    "work_id": ruling.work_id,
                    "series_id": str(row.id),
                    "series": row.name,
                    "hardcover_series": link.name,
                    "hardcover_series_id": number,
                    "suggestion": f"{LINK_RULING} {ruling.work_id} {HARDCOVER_REF}{number} {ruling.place} {ruling.name}",
                }
            )
    return warnings


def _relinked_after_merge(state: _State, work_id: str, row: SeriesRow, link: SeriesLink) -> dict[str, Any] | None:
    """When a link the plan writes reaches its row through a Hardcover id or a key a merge
    folded in, and the file removes the work from that merged row: what the report says. The
    removal is superseded by the merge (ADR-110), so the book is back in the merged series,
    and the owner must see it before he approves."""
    removed = [
        (merged, state.file_removes[(work_id, merged)])
        for merged in row.merged_ids
        if (work_id, merged) in state.file_removes
    ]
    if not removed:
        return None
    if link.hardcover_series_id is not None and link.hardcover_series_id in row.alias_hardcover_ids:
        arrived_by = f"{HARDCOVER_REF}{link.hardcover_series_id}"
    elif link.hardcover_series_id is None and link.key in row.alias_keys:
        arrived_by = f"key {link.key!r}"
    else:
        return None
    merged, line = removed[0]
    return {
        "series_id": str(row.id),
        "series": row.name,
        "merged_row": str(merged),
        "removed_line": line,
        "arrived_by": arrived_by,
        "note": (
            f"Linked through {arrived_by}, which a merge folded into this row; the file's line {line!r} names the "
            f"merged row {merged} and no longer holds anything back. To keep the book out, add "
            f"`{REMOVE} {work_id} {row.id}`."
        ),
    }


def _by_connected_keys(
    state: _State, units: Sequence[tuple[_WorkPlan, SeriesLink]]
) -> list[list[tuple[_WorkPlan, SeriesLink]]]:
    """The id-less links grouped by key, keys joined when one row answers to both (its key
    and an alias). Groups in key order; inside a group, the links in the order given."""
    parent: dict[str, str] = {}

    def find(key: str) -> str:
        parent.setdefault(key, key)
        while parent[key] != key:
            parent[key] = parent[parent[key]]
            key = parent[key]
        return key

    for row in state.rows.values():
        first = find(row.match_key)
        for alias in row.alias_keys:
            root = find(alias)
            if root != first:
                parent[max(root, first)] = min(root, first)
                first = min(root, first)
    groups: dict[str, list[tuple[_WorkPlan, SeriesLink]]] = defaultdict(list)
    for unit in units:
        groups[find(unit[1].key)].append(unit)
    return [groups[root] for root in sorted(groups)]


def plan_backfill(catalog: Catalog, inputs: PlanInputs, *, notes: Mapping[str, NoteSeries] | None = None) -> Plan:
    """Decide every operation. Pure: the same catalog and inputs always give the same plan.

    Args:
        catalog: The database as `load_catalog` read it.
        inputs: The recorded answers, the corrections and the scope.
        notes: Work id to what its style-scout note says of its series. A cross-check shown
            in the report only: it changes no operation, and the apply passes none.

    Raises:
        PlanError: The inputs name rows that do not exist or contradict each other.
    """
    _validate(catalog, inputs)
    plan = Plan(inputs=inputs)
    state = _State(catalog)
    operator_rows: set[UUID] = set()
    said: list[_Said] = []
    state.file_removes = {
        (correction.work_id, UUID(correction.series_id)): correction.line()
        for correction in inputs.corrections
        if correction.action == REMOVE
    }
    removed = _plan_corrections(state, catalog, inputs, plan, operator_rows, said)
    merges_blocked = _plan_rulings(state, catalog, inputs, plan, operator_rows, said, removed)
    _one_line_per_link(state, said)
    report_only: dict[str, list[Any]] = {
        "no_two_agree": [],
        "label_outvoted": [],
        "title_bracket_not_read": [],
        "not_settled": [],
        "hardcover_not_found": [],
        "hardcover_failed": [],
        "no_author_credit": [],
        "stored_link_differs": [],
        "links_without_position": [],
        "compilations": [],
        "same_hardcover_book": [],
        "same_position_candidates": [],
        "same_key_rows": [],
        "label_between_series": [],
        "unread_label_forms": [],
        "style_note_says_otherwise": [],
        "suppressed_by_correction": [],
        "held_back_not_a_series": [],
        "ruled_series_hardcover_knows": [],
        "relinked_after_merge": [],
        "merges_blocked": merges_blocked,
        "merge_candidates": [],
        "dismissal_candidates": [],
        "stale_answers": [],
        "not_asked": [],
    }
    sections: dict[str, list[dict[str, Any]]] = {
        "series_created": [],
        "series_adopted": [],
        "works_linked": [],
        "disputes": [],
    }
    by_class: Counter[str] = Counter()
    by_book: dict[int, list[str]] = defaultdict(list)
    answers = {answer.work_id: answer for answer in inputs.answers}
    report_only["ruled_series_hardcover_knows"] = _ruled_series_hardcover_knows(state, inputs, answers, said)
    pending: list[_WorkPlan] = []

    for work_id in sorted(set(catalog.works) | set(answers)) if inputs.scope == LINKS else ():
        work, answer = catalog.works.get(work_id), answers.get(work_id)
        if work is None:
            by_class[STALE_ANSWER] += 1
            report_only["stale_answers"].append({"work_id": work_id, "reason": "the work is gone"})
            continue
        ref = {"work_id": work_id, "title": work.title}
        if marker := unread_series_marker(work.title):
            report_only["unread_label_forms"].append({**ref, "marker": marker})
        if not work.authors:
            by_class[NO_AUTHOR_CREDIT] += 1
            report_only["no_author_credit"].append(ref)
            continue
        if answer is None:
            by_class[NOT_ASKED] += 1
            report_only["not_asked"].append(work_id)
            continue
        if (answer.title, answer.authors) != (work.title, work.authors):
            by_class[STALE_ANSWER] += 1
            report_only["stale_answers"].append(
                {**ref, "reason": "the title or the Author credits changed since it was asked"}
            )
            continue
        hardcover = hardcover_links_of(answer.hardcover)
        label = label_of(catalog, work_id, hardcover)
        if answer.hardcover.status == FAILED:
            by_class[HARDCOVER_FAILED] += 1
            report_only["hardcover_failed"].append({**ref, "detail": answer.hardcover.detail})
            continue
        bracket = unread_trailing_bracket(work.title)
        if bracket and _is_the_records_own_title(work.title, answer.hardcover):
            # "We Are Legion (We Are Bob)": Hardcover's record carries the bracket too, so
            # the record is of this very title, not of the title in front of the bracket.
            bracket = None
        if bracket:
            # Never linked, whatever was found: the record is the base title's, and nothing
            # here can tell whether that is this book (the class's definition).
            by_class[BRACKET_NOT_READ] += 1
            report_only["title_bracket_not_read"].append(
                {
                    **ref,
                    "bracket": bracket,
                    "hardcover": {
                        "status": answer.hardcover.status,
                        "book_id": answer.hardcover.book_id,
                        "record_title": answer.hardcover.record_title,
                        "asked_author": answer.hardcover.asked_author,
                        "contributors": list(answer.hardcover.contributors),
                    },
                    "hardcover_series": [
                        {"series": link.name, "position": _decimal_text(link.position)} for link in hardcover or []
                    ],
                }
            )
            continue
        plan.labels[work_id] = label
        decided, claims = series_plan(answer, label)
        klass = _work_class(answer, decided, hardcover, bool(label))
        by_class[klass] += 1
        if answer.hardcover.status == FOUND and answer.hardcover.book_id is not None:
            by_book[answer.hardcover.book_id].append(work_id)
        if answer.hardcover.status in (NO_RECORD, REFUSED, AMBIGUOUS):
            report_only["hardcover_not_found"].append(
                {
                    **ref,
                    "authors": list(work.authors),
                    "status": answer.hardcover.status,
                    "detail": answer.hardcover.detail,
                    "label_used": bool(label),
                    **({"note": AMBIGUOUS_NOTE} if answer.hardcover.status == AMBIGUOUS else {}),
                }
            )
        for ruling in decided.rulings:
            entry = _ruling_json(work_id, answer, ruling, claims)
            sections["disputes"].append(entry)
            if ruling.outcome == compare.LABEL_OUTVOTED:
                report_only["label_outvoted"].append(entry)
            elif ruling.outcome == compare.NO_TWO_AGREE:
                report_only["no_two_agree"].append(entry)
            elif ruling.outcome == compare.NOT_SETTLED:
                report_only["not_settled"].append(entry)

        # A link the corrections file removes is not planned again. It is matched to the
        # series row the file names BEFORE the writer plans (by Hardcover id when both have
        # one, else by key), so a label whose row holds no other book cannot come back as a
        # new row; the check after the writer's plan is the backstop.
        # A row the same file then merged away holds nothing back: on the next run the
        # removal is superseded by the merge, and this run must plan what that one will.
        removed_rows = [
            state.rows[series_id]
            for removed_work, series_id in sorted(removed, key=str)
            if removed_work == work_id and series_id in state.rows
        ]
        suppressed: dict[SeriesLink, SeriesRow] = {}
        held_now = [link.stored() for link in state.links_of(work_id).values()]
        for link in decided.links:
            for row in removed_rows:
                if _is_series(link, row):
                    suppressed.setdefault(link, row)
            # The owner's stored link to the same series stands in for the work's label of it
            # (ADR-110): the writer's own rule, so the report names what the writer does.
            if (stand_in := service.stood_in_by_operator(state.rows.values(), held_now, link)) is not None:
                suppressed.setdefault(link, stand_in)
        pending.append(_WorkPlan(work_id, work, answer, klass, decided, dict(state.links_of(work_id)), suppressed))

    # The writer's plan, in TWO rounds over every work: first the links that carry a Hardcover
    # series id, then the ones that do not (a label's). An id-less link belongs to the row of
    # its key that holds a book by the same author, a Hardcover row first; planned work by
    # work, a label met before its author's first Hardcover-linked book would get a row of
    # its own, and the next dry run would then link the same work to the Hardcover row too.
    for item in pending:
        with_ids = [link for link in item.decided.links if link.key and link.hardcover_series_id is not None]
        _plan_writes_for(state, plan, sections, report_only, removed, item, with_ids)

    # Round two is run to a fixpoint, so that it does not depend on the works' ids:
    # 1. a link that needs no row (the corrections file removes it, or the work is already
    #    linked under its key) is settled first;
    # 2. then the links that find a HARDCOVER row of their key holding a book by the work's
    #    author, decided a generation at a time against one snapshot of the rows: exactly one
    #    such row and the link joins it; several (two Hardcover series whose names fold to one
    #    key) and nothing says which is meant, so the work is NOT linked and is listed
    #    (`label_between_series`). The writer would take the older row, which for rows made in
    #    this run means the lower work id;
    # 3. then a link that finds an id-less row; and only when no link finds any row does one
    #    link, the first in work order, create its own. After every step the rounds start
    #    again, so the links that can now find a row do so before the next creation. (A
    #    crossover by A and B joins A's Hardcover row; the row then holds a book by B, so B's
    #    side story joins it too, whichever of the two has the lower id.)
    # Among several id-less rows of one key that existed BEFORE the run, which one a work
    # joins can still depend on the order; `same_key_rows` lists such rows.
    id_less = [
        (item, link) for item in pending for link in item.decided.links if link.key and link.hardcover_series_id is None
    ]
    waiting: list[tuple[_WorkPlan, SeriesLink]] = []

    def settled(item: _WorkPlan, link: SeriesLink) -> bool:
        return link in item.suppressed or any(
            state.rows[series_id].answers_to(link.key) for series_id in state.links_of(item.work_id)
        )

    def hardcover_rows(item: _WorkPlan, link: SeriesLink) -> list[SeriesRow]:
        mine = state.work_keys[item.work_id]
        found = [
            row for row in state.answering(link.key) if row.hardcover_series_id is not None and row.author_keys & mine
        ]
        return sorted(found, key=lambda row: str(row.id))

    def step(unit: tuple[_WorkPlan, SeriesLink], only: SeriesRow | None = None) -> None:
        waiting.remove(unit)
        _plan_writes_for(state, plan, sections, report_only, removed, unit[0], [unit[1]], only=only)

    # Links whose keys no row connects cannot affect each other (a row answers to its own
    # key and its aliases, and a row made here answers to one key), so each group of
    # connected keys is settled on its own: the fixpoint is over a handful of links, not
    # over every label in the catalog.
    for waiting in _by_connected_keys(state, id_less):
        while waiting:
            if ready := [unit for unit in waiting if settled(*unit)]:
                for unit in ready:
                    step(unit)
                continue
            if generation := [(unit, rows) for unit in waiting if (rows := hardcover_rows(*unit))]:
                for unit, rows in generation:
                    if len(rows) == 1:
                        step(unit, rows[0])
                        continue
                    waiting.remove(unit)
                    item, link = unit
                    report_only["label_between_series"].append(
                        {
                            "work_id": item.work_id,
                            "title": item.work.title,
                            "label": _place_text(link),
                            "candidates": [
                                {
                                    "series_id": str(row.id),
                                    "name": row.name,
                                    "hardcover_series_id": row.hardcover_series_id,
                                }
                                for row in rows
                            ],
                        }
                    )
                continue
            finder = next(
                (
                    unit
                    for unit in waiting
                    if service.row_of(state.answering(unit[1].key), unit[1], state.work_keys[unit[0].work_id])
                    is not None
                ),
                None,
            )
            step(finder or waiting[0])  # no link finds a row: the first one, in work order, creates its own
    # A label that was linked EARLIER (an applied trial, the live path) while its author had
    # one Hardcover series of that name, and now has two: the link is left as it is, and the
    # work is listed like one that was never linked, with the row it holds.
    not_linked = {(entry["work_id"], entry["label"]["series"]) for entry in report_only["label_between_series"]}
    for entry in report_only["label_between_series"]:
        entry["linked_to"] = None
    for item, link in id_less:
        if link in item.suppressed or (item.work_id, link.name) in not_linked:
            continue
        held = [
            series_id
            for series_id in sorted(state.links_of(item.work_id), key=str)
            if state.rows[series_id].answers_to(link.key)
        ]
        rows = hardcover_rows(item, link)
        if held and len(rows) > 1:
            report_only["label_between_series"].append(
                {
                    "work_id": item.work_id,
                    "title": item.work.title,
                    "label": _place_text(link),
                    "candidates": [
                        {"series_id": str(row.id), "name": row.name, "hardcover_series_id": row.hardcover_series_id}
                        for row in rows
                    ],
                    "linked_to": str(held[0]),
                }
            )
    report_only["label_between_series"].sort(key=lambda entry: (entry["work_id"], entry["label"]["series"]))

    for item in pending:
        if not item.wrote:
            continue
        ref = {"work_id": item.work_id, "title": item.work.title}
        note = (notes or {}).get(item.work_id)
        note_check = None if note is None else _note_check(note, item.decided.links)
        sections["works_linked"].append(
            {
                **ref,
                "authors": list(item.work.authors),
                "class": item.klass,
                "hardcover": {
                    "status": item.answer.hardcover.status,
                    "book_id": item.answer.hardcover.book_id,
                    "record_title": item.answer.hardcover.record_title,
                    "asked_author": item.answer.hardcover.asked_author,
                    "contributors": list(item.answer.hardcover.contributors),
                },
                "links": item.listed,
                "style_note": None
                if note is None
                else {"series": note.series, "position": _decimal_text(note.position), "check": note_check},
            }
        )
        if note is not None and note_check != "agrees":
            report_only["style_note_says_otherwise"].append(
                {
                    **ref,
                    "note_series": note.series,
                    "note_position": _decimal_text(note.position),
                    "check": note_check,
                }
            )

    for book_id in sorted(book for book, works in by_book.items() if len(works) > 1):
        report_only["same_hardcover_book"].append(
            {
                "hardcover_book_id": book_id,
                "works": [{"work_id": w, "title": catalog.works[w].title} for w in by_book[book_id]],
            }
        )
    report_only["same_position_candidates"] = _same_position_candidates(state, catalog)
    report_only["same_key_rows"] = _same_key_rows(state)
    report_only["merge_candidates"] = _merge_candidates(state, catalog)
    report_only["dismissal_candidates"] = _dismissal_candidates(state, catalog)
    # The removal's own entry ("removal_in_force", "remove_link" or "superseded_by_merge")
    # must not read as if the book stays out when this same plan links it back in.
    for relink in report_only["relinked_after_merge"]:
        for entry in plan.sections.get("corrections", []):
            if entry["line"] == relink["removed_line"]:
                entry["relinked_by_this_plan"] = {
                    "series_id": relink["series_id"],
                    "series": relink["series"],
                    "arrived_by": relink["arrived_by"],
                }
                entry["note"] = relink["note"]

    plan.sections = {
        **sections,
        "corrections": plan.sections.get("corrections", []),
        "rulings": plan.sections.get("rulings", []),
    }
    plan.report_only = report_only
    plan.by_class = {name: by_class.get(name, 0) for name in WORK_CLASSES}
    plan.measures = _measures(state)
    plan.after = state.catalog(catalog.works)
    plan.id_less_links = sum(1 for item, link in id_less if link not in item.suppressed)
    return plan


def _main_volume(link: LinkRow) -> bool:
    position = link.position
    return (
        position is not None
        and position >= 1
        and position == position.to_integral_value()
        and link.position_end is None
        and not link.is_compilation
    )


def _same_position_candidates(state: _State, catalog: Catalog) -> list[dict[str, Any]]:
    """Works that share an Author credit and sit at one main-volume position of one series
    row, and at different positions in no series they share (the design's identity slice,
    as a list for the reviewer: nothing is merged here)."""
    out: list[dict[str, Any]] = []
    for series_id in sorted(state.members, key=str):
        at: dict[Decimal, list[str]] = defaultdict(list)
        for work_id in sorted(state.members[series_id]):
            link = state.held.get(work_id, {}).get(series_id)
            if link is not None and _main_volume(link):
                at[link.position].append(work_id)
        for position in sorted(at):
            group = at[position]
            pairs = [
                (first, second)
                for index, first in enumerate(group)
                for second in group[index + 1 :]
                if state.work_keys.get(first, frozenset()) & state.work_keys.get(second, frozenset())
                and not _apart_elsewhere(state, first, second)
            ]
            members = sorted({work for pair in pairs for work in pair})
            if members:
                out.append(
                    {
                        "series_id": str(series_id),
                        "series": state.rows[series_id].name,
                        "position": _decimal_text(position),
                        "works": [{"work_id": w, "title": catalog.works[w].title} for w in members],
                    }
                )
    return out


def _same_key_rows(state: _State) -> list[dict[str, Any]]:
    """Rows of one key that hold books of one author, at least one of the two unknown to
    Hardcover: by the writer's own rule (R2) they are one series, stored twice. Two rows
    Hardcover both knows are two series by its word and are left out."""
    by_key: dict[str, list[SeriesRow]] = defaultdict(list)
    for row in state.rows.values():
        if not row.not_a_series:
            by_key[row.match_key].append(row)
    out: list[dict[str, Any]] = []
    for key in sorted(by_key):
        rows = sorted(by_key[key], key=lambda row: str(row.id))
        together: set[UUID] = set()
        shared: set[str] = set()
        for index, first in enumerate(rows):
            for second in rows[index + 1 :]:
                common = first.author_keys & second.author_keys
                if common and (first.hardcover_series_id is None or second.hardcover_series_id is None):
                    together |= {first.id, second.id}
                    shared |= common
        if together:
            out.append(
                {
                    "match_key": key,
                    "shared_authors": sorted(shared),
                    "rows": [
                        {
                            "series_id": str(row.id),
                            "name": row.name,
                            "hardcover_series_id": row.hardcover_series_id,
                            "works": len(state.members.get(row.id, ())),
                        }
                        for row in rows
                        if row.id in together
                    ],
                }
            )
    return out


# Report only: no key and no row is ever changed by these lists (the owner's review of
# 2026-12-25: dropping kind words globally would join an umbrella with its arc and two
# authors' series). The kind words are `names.AGREEING_KIND_WORDS`.
_ALTERNATE_ORDER = re.compile(r"chronolog|publication order|reading order|release order|story order", re.IGNORECASE)


def _row_ref(row: SeriesRow) -> str:
    """How a ruling line names the row: by its Hardcover id when it has one (that survives a
    merge), else by its row id."""
    return f"{HARDCOVER_REF}{row.hardcover_series_id}" if row.hardcover_series_id is not None else str(row.id)


def _listed_row(state: _State, catalog: Catalog, row: SeriesRow) -> dict[str, Any]:
    """A row as a ruling list shows it: id, name, Hardcover id, the Author credits of its
    works, how many works it holds, and every other row it shares a work with."""
    members = state.members.get(row.id, set())
    authors = sorted(
        {name for work_id in members if work_id in catalog.works for name in catalog.works[work_id].authors}
    )
    shares = []
    for other in sorted(state.rows.values(), key=lambda other: str(other.id)):
        shared = len(members & state.members.get(other.id, set())) if other.id != row.id else 0
        if shared:
            shares.append({"series_id": str(other.id), "name": other.name, "shared_works": shared})
    return {
        "series_id": str(row.id),
        "name": row.name,
        "hardcover_series_id": row.hardcover_series_id,
        "authors": authors,
        "works": len(members),
        "shares_works_with": shares,
    }


def _merge_candidates(state: _State, catalog: Catalog) -> list[dict[str, Any]]:
    """Pairs of rows that look like one series, for the owner's merge rulings. Two rules:

    * `same_name`: one key and an Author credit in common, UNLESS both carry Hardcover ids
      and share a work: that is an umbrella series and its arc ("Red Rising Saga" beside
      "Red Rising", which fold to one key), two series by Hardcover's word;
    * `name_with_kind_word`: a row Hardcover does not know whose key equals another row's of
      the same author once one trailing duet, duology, trilogy, quartet, saga or series is
      dropped (a label's own "Sinners" beside Hardcover's "Sinners Duet").

    Never across authors; rows ruled not a series are left out. Each pair carries the merge
    line that would join it: the row Hardcover does not know into the one it knows, else the
    row with fewer works into the one with more (the lower id stays on a tie). Nothing is
    planned."""
    rows = sorted((row for row in state.rows.values() if not row.not_a_series), key=lambda row: str(row.id))
    out: list[dict[str, Any]] = []
    for index, first in enumerate(rows):
        for second in rows[index + 1 :]:
            shared_authors = first.author_keys & second.author_keys
            if not shared_authors:
                continue
            if first.match_key == second.match_key:
                both_known = first.hardcover_series_id is not None and second.hardcover_series_id is not None
                if both_known and state.members.get(first.id, set()) & state.members.get(second.id, set()):
                    continue
                rule = "same_name"
            elif (first.hardcover_series_id is None or second.hardcover_series_id is None) and names.without_kind_word(
                first.match_key
            ) == names.without_kind_word(second.match_key):
                rule = "name_with_kind_word"
            else:
                continue
            survivor, merged = first, second
            if (first.hardcover_series_id is None) != (second.hardcover_series_id is None):
                survivor, merged = (second, first) if first.hardcover_series_id is None else (first, second)
            elif len(state.members.get(second.id, ())) > len(state.members.get(first.id, ())):
                survivor, merged = second, first
            out.append(
                {
                    "rule": rule,
                    "shared_authors": sorted(shared_authors),
                    "rows": [_listed_row(state, catalog, first), _listed_row(state, catalog, second)],
                    "ruling": f"{MERGE_RULING} {_row_ref(merged)} {INTO} {_row_ref(survivor)}",
                }
            )
    return out


def _dismissal_candidates(state: _State, catalog: Catalog) -> list[dict[str, Any]]:
    """Rows that may not be series for this catalog, in groups, for the owner's not_a_series
    rulings: `no_work` (nothing is linked: a removed link leaves its row behind, and this tool
    never deletes a row it did not merge away), `no_position` (no link has a position: an
    imprint, a universe, a typo row), and `alternate_order` (the name marks another ordering,
    and another row holds more than half of its works). Rows already ruled out are left out.
    Each entry carries the line that would dismiss it; nothing is planned."""
    out: list[dict[str, Any]] = []
    rows = sorted((row for row in state.rows.values() if not row.not_a_series), key=lambda row: str(row.id))
    for row in rows:
        members = state.members.get(row.id, set())
        entry = {
            **_listed_row(state, catalog, row),
            "series": row.name,
            "ruling": f"{NOT_A_SERIES_RULING} {_row_ref(row)}",
        }
        if not members:
            out.append({**entry, "reason": "no_work"})
            continue
        if all(state.held[work_id][row.id].position is None for work_id in members):
            out.append({**entry, "reason": "no_position"})
            continue
        if _ALTERNATE_ORDER.search(row.name):
            best = max(
                (
                    (len(members & state.members.get(other.id, set())), str(other.id), other)
                    for other in rows
                    if other.id != row.id
                ),
                default=None,
            )
            if best is not None and best[0] * 2 > len(members):
                out.append(
                    {
                        **entry,
                        "reason": "alternate_order",
                        "other_series_id": str(best[2].id),
                        "other_series": best[2].name,
                        "shared_works": best[0],
                    }
                )
    return out


def _apart_elsewhere(state: _State, first: str, second: str) -> bool:
    mine, theirs = state.held.get(first, {}), state.held.get(second, {})
    for series_id in set(mine) & set(theirs):
        a, b = mine[series_id], theirs[series_id]
        if a.position is not None and b.position is not None and a.place != b.place:
            return True
    return False


def _measures(state: _State) -> dict[str, Any]:
    """The catalog as the plan leaves it: the design's "Measure" for slice 1."""
    linked = {work_id: links for work_id, links in state.held.items() if links}
    by_source: Counter[str] = Counter()
    for links in linked.values():
        for link in links.values():
            by_source[f"{link.source}+{link.agreed_with}" if link.agreed_with else link.source] += 1
    return {
        "works_with_a_link": len(linked),
        "works_in_more_than_one_series": sum(1 for links in linked.values() if len(links) > 1),
        "works_linked_from_a_label_only": sum(
            1 for links in linked.values() if all(link.source == TITLE_LABEL for link in links.values())
        ),
        "links": sum(len(links) for links in linked.values()),
        "links_by_source": dict(sorted(by_source.items())),
        "series_rows": len(state.rows),
        "series_rows_hardcover_knows": sum(1 for row in state.rows.values() if row.hardcover_series_id is not None),
        "series_rows_not_a_series": sum(1 for row in state.rows.values() if row.not_a_series),
    }


# --- asking the sources (no database session may be open) ------------------------------------------


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


SEARCH_REQUEST = "search"
BOOK_REQUEST = "book"


def _request_kind(kwargs: Mapping[str, Any]) -> str:
    """Which of the scout's two requests this is, from the query it sends."""
    body = kwargs.get("json")
    query = body.get("query") if isinstance(body, dict) else None
    return SEARCH_REQUEST if isinstance(query, str) and "search(" in query else BOOK_REQUEST


def _graphql_refusal(answer: object, kind: str = BOOK_REQUEST) -> str | None:
    """Why a GraphQL answer is not an answer, or None. Hardcover answers a query it could not
    run (a timeout, a throttle, a field it no longer has) with HTTP 200 and `errors`; the
    scout logs that and carries on with no data, which a lookup reads as "no such book".
    A degraded search can also answer with no `errors` and no list of hits, and a book
    request with no list of books. Messages only: never the request."""
    if not isinstance(answer, dict):
        return None
    errors = answer.get("errors")
    if errors:
        found = [str(e.get("message")) for e in errors if isinstance(e, dict)] if isinstance(errors, list) else []
        return "; ".join(found)[:300] or "no message"
    if "data" not in answer:
        return None  # no answer at all: the scout raises for that itself
    data = answer["data"]
    if not isinstance(data, dict):
        return "no data"
    if kind == SEARCH_REQUEST:
        search = data.get("search")
        results = search.get("results") if isinstance(search, dict) else None
        if not isinstance(results, dict) or not isinstance(results.get("hits"), list):
            return "the search answered without a list of hits"
    elif not isinstance(data.get("books"), list):
        # An empty list is an answer ("no such book"). No list at all is not: the scout then
        # tries its thinner requests and, with none answered, reports nothing found.
        return "the book request answered without a list of books"
    return None


def _links_judge(answer: object, kwargs: Mapping[str, Any]) -> tuple[str, str | None]:
    kind = _request_kind(kwargs)
    return kind, _graphql_refusal(answer, kind)


class _Paced:
    """Wraps a scout's request seam: spaces requests, counts them, and notes every answer
    that was not one (`refusals`: which request, and why)."""

    def __init__(
        self,
        scout,
        interval: float,
        sleep: Callable[[float], None],
        clock: Callable[[], float],
        *,
        judge: Callable[[object, Mapping[str, Any]], tuple[str, str | None]] | None = None,
    ):
        """`judge(answer, request kwargs)` names the request and why its answer is not one
        (None when it is); by default the links lookup's two requests (`_graphql_refusal`)."""
        self.requests = 0
        self.refusals: list[tuple[str, str]] = []
        self._last: float | None = None
        inner = scout._make_request

        def paced(method: str, url: str, **kwargs):
            if self._last is not None:
                wait = interval - (clock() - self._last)
                if wait > 0:
                    sleep(wait)
            self._last = clock()
            self.requests += 1
            answer = inner(method, url, **kwargs)
            kind, refusal = judge(answer, kwargs) if judge is not None else _links_judge(answer, kwargs)
            if refusal is not None:
                self.refusals.append((kind, refusal))
            return answer

        scout._make_request = paced


NOBODY_LISTED = "author: the record lists no contributor, so nothing confirms it is this author's book"
MAX_CONTRIBUTORS = 20


def why_not_this_book(scout, record: dict, *, title: str, credit: str) -> str | None:
    """Why a source's record does not stand behind `credit` as an author of `title`, or None
    when it does. The rule is the write path's own, `ScoutManager.supporting` (GH #304): the
    wrong-book guard accepts the record AND the record lists that name. Only the wording of
    the refusal is added here: the guard's own reason, or `NOBODY_LISTED` for a record the
    guard accepts because it lists no contributor at all."""
    if ScoutManager().supporting([(scout, record)], title=title, author=credit):
        return None
    return judge_record(record, title=title, author=credit) or NOBODY_LISTED


def _listed_names(record: Mapping[str, Any]) -> tuple[str, ...]:
    """The names a record lists, as text, in its order (authors and any other credit)."""
    found = [name.strip() for name in contributor_names(dict(record)) if isinstance(name, str) and name.strip()]
    return tuple(dict.fromkeys(found))[:MAX_CONTRIBUTORS]


def ask_hardcover_about(work: WorkRow, scout, watch: _Paced, *, now: Callable[[], str] = _now) -> HardcoverAnswer:
    """One work's answer (the module docstring's "WHICH BOOK"). Call with no session open.

    Asked under each Author credit in name order, at most `MAX_CREDITS`; every record goes
    through `judge_record` with the stored title and the credit asked under; the accepted
    records must be one Hardcover book. A request that failed, or that Hardcover refused
    (`watch.refusals`), under ANY of the credits fails the whole answer: what that credit
    would have led to is not known.

    One thing is stricter here than in the guard, which is not changed: after the guard
    accepts a record, the credit asked under must be LISTED on it (`why_not_this_book`: the
    write path's own `ScoutManager.supporting`, GH #304). The guard accepts a direct title
    match when the record lists no contributor at all (for a book a reader has just looked
    up, that finds books whose records are thin); here it would link a work to a
    same-titled record that names nobody.

    Args:
        work: The work as stored.
        scout: A `HardcoverScout`.
        watch: The wrapper on that scout's request seam.
    """
    credits = work.authors[:MAX_CREDITS]
    accepted: list[tuple[str, dict]] = []
    reasons: list[str] = []
    refused = False

    def failed(detail: str) -> HardcoverAnswer:
        return HardcoverAnswer(FAILED, credits_asked=credits, detail=detail[:400], asked_at=now())

    for credit in credits:
        refusals_before = len(watch.refusals)
        try:
            record = scout.search(work.title, credit, format=ASK_FORMAT)
        except Exception as error:  # noqa: BLE001 - one work's failure is recorded, not fatal
            # The scout raises SourceUnavailableError when Hardcover did not answer (an outage,
            # a timeout, a bad key, the daily limit): a failure, never "no record".
            return failed(f"{type(error).__name__}: {error}"[:300])
        if isinstance(record, dict) and record.get("lookup_incomplete") is True:
            # GH #230: the scout's second search got no answer and it kept page 1's pick. A
            # request that failed is not a GraphQL refusal, so `watch` does not see it here.
            return failed(f"{credit}: Hardcover's lookup did not finish (its second search failed)")
        new = watch.refusals[refusals_before:]
        said = "; ".join(dict.fromkeys(message for _kind, message in new))
        whole = bool(record) and _recorded_links(record.get("series_links")) is not None
        if any(kind == SEARCH_REQUEST for kind, _message in new) or (new and not whole):
            # Whatever the scout made of it (no hit, no book, a record without its series
            # part): Hardcover did not answer the question. Never "no record". The one
            # refusal that is NOT a failure is of a part of the book request that the
            # scout's own retry left out, when the record still came back with its series
            # links: the question was answered.
            return failed(f"Hardcover refused a request ({said})")
        if new:
            reasons.append(f"{credit}: a part of the book request was refused and the scout's retry answered ({said})")
        if not record:
            reasons.append(f"{credit}: no record")
            continue
        refusal = why_not_this_book(scout, record, title=work.title, credit=credit)
        if refusal is not None:
            refused = True
            reasons.append(f"{credit}: {refusal}")
            continue
        if not whole:
            # The scout dropped the series part of its request (Hardcover refused it): the
            # record says nothing about series, which must not read as "lists none".
            return failed("Hardcover answered without the series part of the request")
        accepted.append((credit, record))
    detail = "; ".join(reasons)[:600]
    if not accepted:
        return HardcoverAnswer(REFUSED if refused else NO_RECORD, credits_asked=credits, detail=detail, asked_at=now())
    books = {record.get("hardcover_book_id") for _credit, record in accepted}
    if len(books) > 1 or None in books:
        found = ", ".join(f"{credit}: book {record.get('hardcover_book_id')}" for credit, record in accepted)
        why = (
            "an accepted record carries no Hardcover book id"
            if None in books
            else "the credits lead to different books"
        )
        return HardcoverAnswer(AMBIGUOUS, credits_asked=credits, detail=f"{why} ({found})"[:600], asked_at=now())
    credit, record = accepted[0]
    book_id = record.get("hardcover_book_id")
    return HardcoverAnswer(
        FOUND,
        asked_author=credit,
        credits_asked=credits,
        book_id=book_id if isinstance(book_id, int) and not isinstance(book_id, bool) else None,
        record_title=record.get("title") if isinstance(record.get("title"), str) else "",
        series_links=tuple(_recorded_links(record.get("series_links")) or ()),
        detail=detail,
        asked_at=now(),
        contributors=_listed_names(record),
    )


@dataclass(frozen=True)
class AskOutcome:
    """How one round of asking went.

    Attributes:
        asked: Works asked about in this run.
        requests: Requests handed to the scout in this run.
        stopped: Why the round stopped early, or None when every work was asked about.
    """

    asked: int
    requests: int
    stopped: str | None = None


def ask_hardcover(
    works: Mapping[str, WorkRow],
    scout,
    *,
    on_answer: Callable[[str, WorkRow, HardcoverAnswer], None],
    interval: float = DEFAULT_REQUEST_INTERVAL,
    max_requests: int = DEFAULT_MAX_REQUESTS,
    stop_after_failures: int = DEFAULT_STOP_AFTER_FAILURES,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    progress: Callable[[str], None] = print,
) -> AskOutcome:
    """Ask Hardcover about each work, in id order. Call with NO database session open.

    Args:
        works: The works to ask about (each has an Author credit).
        scout: A `HardcoverScout` (its request seam is paced and counted).
        on_answer: Called with each answer as soon as it is had (the checkpoint).
        interval: Least seconds between two requests.
        max_requests: Stop before a work whose worst case would pass this many requests.
        stop_after_failures: Stop after this many works in a row failed.
    """
    paced = _Paced(scout, interval, sleep, clock)
    asked = failures = 0
    for work_id in sorted(works):
        work = works[work_id]
        worst = WORST_REQUESTS_PER_CREDIT * len(work.authors[:MAX_CREDITS])
        if paced.requests + worst > max_requests:
            return AskOutcome(asked, paced.requests, f"the request budget (--max-requests {max_requests}) is used up")
        answer = ask_hardcover_about(work, scout, paced)
        on_answer(work_id, work, answer)
        asked += 1
        failures = failures + 1 if answer.status == FAILED else 0
        if failures >= stop_after_failures:
            return AskOutcome(
                asked,
                paced.requests,
                f"Hardcover failed for {failures} works in a row (last: {answer.detail})",
            )
        if asked % PROGRESS_EVERY == 0:
            progress(f"  Hardcover: {asked} of {len(works)} works asked ({paced.requests} requests)")
    return AskOutcome(asked, paced.requests)


class _Watched:
    """Wraps the Open Library scout's request seam: counts requests, and the ones that
    failed or were not sent (its search swallows both and answers "nothing")."""

    def __init__(self, scout):
        self.requests = self.failures = 0
        inner = scout._fetch_json

        def watched(method: str, url: str, **kwargs):
            self.requests += 1
            try:
                return inner(method, url, **kwargs)
            except SourceUnavailableError:
                self.failures += 1
                raise

        scout._fetch_json = watched


def ask_open_library_about(
    work: WorkRow,
    hardcover: HardcoverAnswer,
    scout,
    watch: _Watched,
    *,
    label: Sequence[SeriesLink] | None = None,
    now: Callable[[], str] = _now,
) -> OpenLibraryAnswer:
    """Open Library's opinion on one work whose label disagrees with Hardcover: its scout's
    own search (the work's series link, its editions' series text), the guard, and the
    work's subjects when the vote wants them (`compare.subjects_wanted`). `label` as for
    `subjects_missing`."""
    credit = hardcover.asked_author or (work.authors[0] if work.authors else "")
    failed_before = watch.failures
    try:
        record = scout.search(work.title, credit, format=ASK_FORMAT)
    except Exception as error:  # noqa: BLE001 - one work's failure is recorded, not fatal
        return OpenLibraryAnswer(
            FAILED,
            credit,
            failed_requests=max(1, watch.failures - failed_before),
            detail=f"{type(error).__name__}: {error}"[:300],
            asked_at=now(),
        )
    if not record:
        failed = watch.failures - failed_before
        return OpenLibraryAnswer(FAILED if failed else NO_RECORD, credit, failed_requests=failed, asked_at=now())
    # As for Hardcover's record: a vote needs the author on the record.
    refusal = why_not_this_book(scout, record, title=work.title, credit=credit)
    if refusal is not None:
        return OpenLibraryAnswer(REFUSED, credit, detail=str(refusal)[:300], asked_at=now())
    series = _recorded_open_library(record.get("open_library_series")) or {
        "work_key": None,
        "work": [],
        "editions": None,
    }
    subjects: tuple[str, ...] | None = None
    label = names.label_links(work.title) if label is None else label
    wanted = compare.subjects_wanted(label, hardcover_links_of(hardcover), series)
    if wanted is not None:
        try:
            subjects = tuple(scout.work_subjects(wanted))
        except (SourceUnavailableError, ValueError):
            subjects = None
    return OpenLibraryAnswer(
        FOUND,
        credit,
        record=series,
        subjects=subjects,
        failed_requests=watch.failures - failed_before,
        asked_at=now(),
    )


def ask_open_library(
    works: Mapping[str, tuple[WorkRow, HardcoverAnswer]],
    scout,
    *,
    on_answer: Callable[[str, WorkRow, OpenLibraryAnswer], None],
    labels: Mapping[str, Sequence[SeriesLink]] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    progress: Callable[[str], None] = print,
) -> AskOutcome:
    """Ask Open Library about each disputed work. Call with NO database session open.
    `labels` is what each work's label says (`label_of`).

    The scout paces itself (its process-wide gate). After an ask with a failed request the
    gate is paused, so this waits the pause out before the next work, and stops asking after
    `OPEN_LIBRARY_STOP_AFTER_FAILURES` such works in a row: the rest stay not settled, and
    the next dry run with the same checkpoint asks again.
    """
    watch = _Watched(scout)
    asked = failures = 0
    for work_id in sorted(works):
        work, hardcover = works[work_id]
        answer = ask_open_library_about(work, hardcover, scout, watch, label=(labels or {}).get(work_id))
        on_answer(work_id, work, answer)
        asked += 1
        if answer.failed_requests:
            failures += 1
            if failures >= OPEN_LIBRARY_STOP_AFTER_FAILURES:
                return AskOutcome(asked, watch.requests, f"Open Library failed for {failures} works in a row")
            sleep(open_library.FAILURE_PAUSE_SECONDS + 1)
        else:
            failures = 0
        if asked % PROGRESS_EVERY == 0:
            progress(f"  Open Library: {asked} of {len(works)} works asked ({watch.requests} requests)")
    return AskOutcome(asked, watch.requests)


# --- the checkpoint -------------------------------------------------------------------------------

HARDCOVER_SOURCE = "hardcover"
OPEN_LIBRARY_SOURCE = "open_library"


def _asks_the_same(kept: str, title: str) -> bool:
    """Whether an answer kept for a title answers the question about the title now stored: the same title, or
    the same without the series label (and the spaces) it has lost since (ADR-129). Every source is searched
    without the label (`record_guard.search_title`), so nothing else would be asked. The other way round the
    label is new, and is asked about."""
    from agentic_librarian.pitches.title_match import fold_title, without_series_label

    if title in (kept, " ".join(kept.split())):
        return True
    bare = without_series_label(kept)
    return bare is not None and not names.label_links(title) and fold_title(bare) == fold_title(title)


class Checkpoint:
    """The answers fetched so far, in a local JSON-lines file: a header line, then one line
    per answer, each flushed to disk before the next request. A later line for the same
    source and work replaces an earlier one. Catalog data only.

    The file handling (the header check, the torn last line, the flush before the next
    request) is shared: the series order report's checkpoint (etl/series_order.py) is a
    subclass with its own `tool`, `version` and `_key_of`."""

    tool = TOOL_NAME
    version = CHECKPOINT_VERSION

    def __init__(self, path: Path, database: str):
        self.path = path
        self.database = database
        self._lines: dict[tuple[str, str], dict[str, Any]] = {}

    def _key_of(self, entry: dict[str, Any]) -> tuple[str, str]:
        """The key of a line read back, or an error when it is not one of this tool's answers.

        Raises:
            ValueError, KeyError, TypeError, RepairRefusedError: Not an answer.
        """
        key = (entry["source"], canonical(entry["work_id"], "a checkpoint line's work"))
        if entry["source"] not in (HARDCOVER_SOURCE, OPEN_LIBRARY_SOURCE):
            raise ValueError(entry["source"])
        if not isinstance(entry["title"], str) or not isinstance(entry["answer"], dict):
            raise ValueError("shape")
        _strings(entry["authors"], "authors")
        return key

    def _write(self, key: tuple[str, str], entry: dict[str, Any]) -> None:
        """Append one line and flush it to disk before returning."""
        with self.path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        self._lines[key] = entry

    @classmethod
    def open(cls, where: str, database: str, *, accept_database: str | None = None) -> Checkpoint:
        """Open the checkpoint, creating it when it is not there.

        Args:
            where: A local path.
            database: The database this run reads (`database_label`).
            accept_database: The `database` an existing checkpoint was made against, when
                that is a copy of this one (a rehearsal's answers, used for prod). An answer
                is still used only for a work with the same id, title and Author credits.

        Raises:
            RepairRefusedError: Not a local path, another tool's or another database's file,
                or a damaged one (a line that is not an answer, other than a torn last line,
                which is cut off).
        """
        try:
            parsed = report_store.parse_location(where)
        except ValueError as error:
            raise RepairRefusedError(str(error)) from error
        if not isinstance(parsed, Path):
            raise RepairRefusedError("--checkpoint is a local file: it is appended to after every answer")
        checkpoint = cls(parsed, database)
        header = {"tool": cls.tool, "checkpoint_version": cls.version, "database": database}
        try:
            if not parsed.exists():
                parsed.parent.mkdir(parents=True, exist_ok=True)
                with parsed.open("x", encoding="utf-8", newline="\n") as handle:
                    handle.write(json.dumps(header, ensure_ascii=False) + "\n")
                    handle.flush()
                    os.fsync(handle.fileno())
                return checkpoint
            # Split by BYTES before decoding: a write that died inside a multibyte character
            # leaves a tail that is not UTF-8, and only the complete lines are read.
            complete, _, tail = parsed.read_bytes().rpartition(b"\n")
            whole, torn = complete.decode("utf-8"), tail.decode("utf-8", errors="replace")
        except (OSError, UnicodeDecodeError) as error:
            raise RepairRefusedError(f"cannot use the checkpoint {parsed}: {error}") from error
        lines = whole.split("\n") if whole else []
        try:
            found = json.loads(lines[0]) if lines else None
        except json.JSONDecodeError:
            found = None
        other = {**header, "database": accept_database} if accept_database else None
        if found != header and (other is None or found != other):
            # Checked before anything is written: a file that is not this tool's checkpoint
            # for this database is never touched.
            raise RepairRefusedError(
                f"{parsed} is not this tool's checkpoint for {database} (its first line is "
                f"{(lines[0] if lines else torn)[:200]!r}); choose another --checkpoint, or, if it was made "
                "against a copy of this database, pass --accept-checkpoint-database '<its database>'"
            )
        checkpoint.database = found["database"]
        for number, line in enumerate(lines[1:], start=2):
            try:
                entry = json.loads(line)
                key = checkpoint._key_of(entry)
            except (ValueError, KeyError, TypeError, RepairRefusedError) as error:
                raise RepairRefusedError(
                    f"line {number} of the checkpoint {parsed} is not an answer ({type(error).__name__}); the file "
                    "is damaged. Move it away and start a new one, or remove that line"
                ) from error
            checkpoint._lines[key] = entry
        if tail:
            # A run that died mid-write left an incomplete last line. Cut it off, so the next
            # answer starts on a line of its own; that work is asked about again.
            try:
                with parsed.open("r+b") as handle:
                    handle.truncate(len(complete) + 1)
            except OSError as error:
                raise RepairRefusedError(f"cannot repair the checkpoint {parsed}: {error}") from error
        return checkpoint

    def _append(self, source: str, work_id: str, work: WorkRow, answer: dict[str, Any], **stamp: Any) -> None:
        entry = {
            "source": source,
            "work_id": work_id,
            "title": work.title,
            "authors": list(work.authors),
            **stamp,
            "answer": answer,
        }
        self._write((source, work_id), entry)

    def add_hardcover(self, work_id: str, work: WorkRow, answer: HardcoverAnswer) -> None:
        self._append(HARDCOVER_SOURCE, work_id, work, answer.to_json(), lookup_version=HARDCOVER_LOOKUP_VERSION)

    def add_open_library(self, work_id: str, work: WorkRow, answer: OpenLibraryAnswer) -> None:
        self._append(OPEN_LIBRARY_SOURCE, work_id, work, answer.to_json())

    def _entry(self, source: str, work_id: str, work: WorkRow) -> dict[str, Any] | None:
        entry = self._lines.get((source, work_id))
        if entry is None or entry["authors"] != list(work.authors) or not _asks_the_same(entry["title"], work.title):
            return None
        return entry

    def hardcover(self, work_id: str, work: WorkRow) -> HardcoverAnswer | None:
        """The kept answer for the work as it is now, or None: none kept, kept for another
        title or other credits, or a failure (never final)."""
        entry = self._entry(HARDCOVER_SOURCE, work_id, work)
        if entry is None or entry.get("lookup_version") != HARDCOVER_LOOKUP_VERSION:
            return None
        answer = HardcoverAnswer.from_json(entry["answer"])
        return None if answer.status == FAILED else answer

    def older_lookup(self, work_id: str, work: WorkRow) -> bool:
        """Whether a kept Hardcover answer to this question was given by an older version of the
        scout's lookup (GH #230; no stamp, or another one): it is asked again. Open Library's
        answers carry no stamp: its lookup did not change with the Hardcover one."""
        entry = self._entry(HARDCOVER_SOURCE, work_id, work)
        if entry is None or entry.get("lookup_version") == HARDCOVER_LOOKUP_VERSION:
            return False
        return HardcoverAnswer.from_json(entry["answer"]).status != FAILED

    def open_library(
        self, work_id: str, work: WorkRow, hardcover: HardcoverAnswer, label: Sequence[SeriesLink] | None = None
    ) -> OpenLibraryAnswer | None:
        """The kept answer, or None: none kept, kept for another title, other credits or
        another Hardcover credit, one with a failed request, or one whose subjects the vote
        now wants and were not read. `label` as for `subjects_missing`."""
        entry = self._entry(OPEN_LIBRARY_SOURCE, work_id, work)
        if entry is None:
            return None
        answer = OpenLibraryAnswer.from_json(entry["answer"])
        final = open_library_is_final(Answer(work_id, work.title, work.authors, hardcover, answer), label)
        return answer if final else None

    def open_library_as_kept(self, work_id: str, work: WorkRow, hardcover: HardcoverAnswer) -> OpenLibraryAnswer | None:
        """The kept answer to the question now asked (this title, these credits, the credit
        Hardcover's record was found under), whatever its state: a failed one reaches the
        report as failed. None when the kept answer is to another question."""
        entry = self._entry(OPEN_LIBRARY_SOURCE, work_id, work)
        if entry is None:
            return None
        answer = OpenLibraryAnswer.from_json(entry["answer"])
        return answer if answer.asked_author == hardcover.asked_author else None

    def hardcover_as_kept(self, work_id: str, work: WorkRow) -> HardcoverAnswer | None:
        """The kept answer whatever its state (a failure is reported as one)."""
        entry = self._entry(HARDCOVER_SOURCE, work_id, work)
        return None if entry is None else HardcoverAnswer.from_json(entry["answer"])


# --- report -----------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Report:
    """The reviewed artifact, as read back for an apply."""

    generated_at: str
    database: str
    inputs: PlanInputs
    operations: tuple[Token, ...]


def plan_sha256(inputs: PlanInputs, operations: Iterable[Token]) -> str:
    """SHA-256 over the inputs (every recorded answer, the corrections) and the sorted
    operation tokens: what an apply consumes."""
    return merge_repair.plan_sha256(inputs.to_json(), operations)


def summarize(plan: Plan, *, run: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """The counts a report states and a test checks against the database."""
    counts = plan.counts()
    answers = plan.inputs.answers
    hardcover = Counter(answer.hardcover.status for answer in answers)
    open_lib = Counter(_open_library_state(answer) for answer in answers if answer.open_library is not None)
    outcomes = Counter(entry["outcome"] for entry in plan.sections.get("disputes", []))
    return {
        "scope": plan.inputs.scope,
        "works_asked": len(answers),
        "works_by_class": plan.by_class,
        "hardcover_answers": {status: hardcover.get(status, 0) for status in HARDCOVER_STATUSES},
        "open_library_answers": dict(sorted(open_lib.items())),
        "disputes_by_outcome": dict(sorted(outcomes.items())),
        "works_linked": len(plan.sections.get("works_linked", [])),
        "series_created": counts[CREATE_SERIES],
        "series_adopted": counts[ADOPT_SERIES],
        "corrections": counts[CORRECT_LINK] + counts[ADD_OPERATOR_LINK] + counts[REMOVE_LINK],
        "rulings": len(plan.inputs.rulings),
        "operations": len(plan.tokens),
        "by_operation": counts,
        "report_only": {name: len(items) for name, items in plan.report_only.items()},
        "after_apply": plan.measures,
        "before_a_full_run": before_a_full_run(plan),
        "run": dict(run) if run is not None else None,
    }


def before_a_full_run(plan: Plan) -> dict[str, Any] | None:
    """Whether a report that covers only PART of the catalog (a `--limit` trial) may be
    applied before the full run without changing where the full run ends. None for a
    corrections-only plan.

    Yes needs BOTH of these, and holds for what a `--limit` trial is: a prefix of the works
    in id order, the same works the full run starts with.

    1. No id-less link: no work linked from a label alone, no label stored as a second name.
       A link that carries a Hardcover series id belongs to the row with that id; an id-less
       one belongs to the row of its name that holds a book by the same author AT THAT
       MOMENT, which an early apply sees less of. The two classes are every way the vote
       keeps an id-less link today (`compare.plan_links`: the label alone when Hardcover
       gave no links, and a `SECOND_NAME` ruling; Hardcover's own links always carry an id).
       `plan.id_less_links` counts the links themselves, so "yes" does not rest on that
       staying true. It counts a label's link that is already stored, too: conservative.
    2. Every answer is FINAL: no work that a later run asks about again (`hardcover_failed`,
       `stale_answer`, a `not_settled` dispute, or a disputed work whose Open Library answer
       the checkpoint will not reuse, whatever outcome it gave today: `open_library_is_final`;
       Codex review of PR #320). A link WITH a Hardcover id is not placed by
       its id alone: when no row has the id yet, it ADOPTS its author's id-less row of that
       key (`service.plan_writes`), and the series that gets there first takes the row. In a
       prefix with final answers that is the same series a full run gives it to. A work
       answered only later can be the one that should have had it (independent review of
       PR #320: a failed request for work 1, and work 2's other series adopts the label row).

    Measured, 2026-12-24, with the same answers in the trial and in the full run: from an
    empty series catalog, 357 of 357 trials with no id-less link equalled one run (1,022
    random catalogs; 66 of 665 others differed); from catalogs a simulated live path had
    linked 30% or 60% of first, 135 of 135 such trials (400 seeds; 69 of them also meet
    condition 2). Seeded catalogs of both kinds are a unit test. Measurements of made-up
    catalogs, not a proof.
    """
    if plan.inputs.scope != LINKS:
        return None
    from_a_label = plan.by_class.get(LABEL_ONLY, 0)
    outcomes = Counter(entry["outcome"] for entry in plan.sections.get("disputes", []))
    second_names = outcomes[compare.SECOND_NAME]
    failed, stale = plan.by_class.get(HARDCOVER_FAILED, 0), plan.by_class.get(STALE_ANSWER, 0)
    disputes = plan.sections.get("disputes", [])
    not_settled = {entry["work_id"] for entry in disputes if entry["outcome"] == compare.NOT_SETTLED}
    unsettled = len(not_settled)
    # Only works the plan ruled on: a stale or failed work is counted above, once.
    ruled_on = {entry["work_id"] for entry in disputes} - not_settled
    retried = sum(
        1
        for answer in plan.inputs.answers
        if answer.work_id in ruled_on and not open_library_is_final(answer, plan.labels.get(answer.work_id))
    )
    why = []
    if from_a_label or second_names or plan.id_less_links:
        why.append(
            f"{plan.id_less_links} link(s) the vote decided on carry no Hardcover series id ({from_a_label} work(s) "
            f"linked from a label alone, {second_names} label(s) stored as a second name; a link that is already "
            "stored is counted, though it plans nothing): where such a link lands depends on what the catalog "
            "holds when it is written"
        )
    if failed or stale or unsettled or retried:
        why.append(
            f"{failed + stale + unsettled + retried} work(s) in this plan will be asked about again ({failed} "
            f"hardcover_failed, {stale} stale_answer, {unsettled} not_settled, {retried} more whose Open Library "
            "answer is asked again): a later answer can change which series takes a row that has no Hardcover id"
        )
    if why:
        return {"safe_to_apply": False, "why": "; and ".join(why)}
    return {
        "safe_to_apply": True,
        "why": "every link in this plan carries a Hardcover series id, and no work in it will be asked about again",
    }


def serialize_report(plan: Plan, *, generated_at: str, database: str, run: Mapping[str, Any] | None = None) -> str:
    """Render the report an operator reviews and ``--apply`` reads back."""
    operations = plan.operations()
    payload = {
        "tool": TOOL_NAME,
        "format_version": FORMAT_VERSION,
        "generated_at": generated_at,
        "database": database,
        "summary": summarize(plan, run=run),
        "classes": CLASSES,
        **plan.sections,
        "report_only": plan.report_only,
        "inputs": plan.inputs.to_json(),
        "plan_sha256": plan_sha256(plan.inputs, operations),
        "operations": [list(token) for token in operations],
    }
    return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"


def _correction_of(item: object) -> Correction:
    if not (isinstance(item, list) and len(item) == 5):
        raise ReportError(f"a correction is malformed: {item!r}")
    action, work_id, series_id, place, compilation = item
    if action not in (SET, REMOVE) or not isinstance(place, str) or not isinstance(compilation, bool):
        raise ReportError(f"a correction is malformed: {item!r}")
    try:
        return Correction(
            action,
            canonical(work_id, "a correction's work"),
            canonical(series_id, "a correction's series"),
            place,
            compilation,
        )
    except PlanError as error:
        raise ReportError(str(error)) from error


def _ruling_of(item: object) -> Ruling:
    """A ruling as the report records it, read back through the file's own reader: a ruling
    the file could not have held is refused."""
    if not (isinstance(item, list) and len(item) == 6 and all(isinstance(value, str) for value in item)):
        raise ReportError(f"a ruling is malformed: {item!r}")
    try:
        (ruling,) = parse_operator_file(Ruling(*item).line())[1]
    except (PlanError, ValueError) as error:
        raise ReportError(f"a ruling is malformed: {item!r} ({error})") from error
    if ruling != Ruling(*item):
        raise ReportError(f"a ruling is malformed: {item!r}")
    return ruling


def parse_report(report_text: str) -> Report:
    """Read back a report written by `serialize_report`.

    Raises:
        ReportError: Not this tool's report, malformed, or its inputs and operations do not
            match their own hash or count (an edited report).
    """
    try:
        payload = json.loads(report_text)
    except json.JSONDecodeError as error:
        raise ReportError(f"the report is not valid JSON ({error})") from error
    if not isinstance(payload, dict) or payload.get("tool") != TOOL_NAME:
        raise ReportError(f"the file is not a series links backfill report (expected tool {TOOL_NAME!r})")
    version = payload.get("format_version")
    if version != FORMAT_VERSION or isinstance(version, bool):
        raise ReportError(f"unsupported report format version {version!r}")
    for name, allowed in (
        ("generated_at", str),
        ("database", str),
        ("inputs", dict),
        ("operations", list),
        ("summary", dict),
    ):
        if not isinstance(payload.get(name), allowed):
            raise ReportError(f"the report has no valid '{name}'")
    raw = payload["inputs"]
    answers_raw, corrections_raw, rulings_raw = raw.get("answers"), raw.get("corrections"), raw.get("rulings")
    if (
        not isinstance(answers_raw, list)
        or not isinstance(corrections_raw, list)
        or not isinstance(rulings_raw, list)
        or raw.get("scope") not in SCOPES
    ):
        raise ReportError("the report's inputs are malformed")
    inputs = PlanInputs(
        answers=tuple(Answer.from_json(answer) for answer in answers_raw),
        corrections=tuple(_correction_of(item) for item in corrections_raw),
        scope=raw["scope"],
        rulings=tuple(_ruling_of(item) for item in rulings_raw),
    )
    operations = []
    for index, token in enumerate(payload["operations"]):
        if (
            not (isinstance(token, list) and token and all(isinstance(value, str) for value in token))
            or token[0] not in OPERATIONS
        ):
            raise ReportError(f"operation {index} is malformed: {token!r}")
        operations.append(tuple(token))
    if len(set(operations)) != len(operations):
        raise ReportError("an operation is listed more than once")
    if payload["summary"].get("operations") != len(operations):
        raise ReportError(
            f"summary.operations is {payload['summary'].get('operations')!r} but the report lists {len(operations)}"
        )
    if payload.get("plan_sha256") != plan_sha256(inputs, operations):
        raise ReportError(
            "the inputs and operations do not match the report's own hash: the report was edited after it was written. "
            "Run a new dry run and review that report."
        )
    return Report(payload["generated_at"], payload["database"], inputs, tuple(sorted(operations)))


# --- database ---------------------------------------------------------------------------------------


def catalog_statements() -> dict[str, Any]:
    """The reads a plan is made from; every one names its columns."""
    return {
        "works": select(Work.id, Work.title),
        "authors": select(WorkContributor.work_id, Author.name)
        .join(Author, Author.id == WorkContributor.author_id)
        .where(WorkContributor.role == AUTHOR_ROLE),
        "series": select(
            SERIES.c.id,
            SERIES.c.name,
            SERIES.c.match_key,
            SERIES.c.alias_keys,
            SERIES.c.hardcover_series_id,
            SERIES.c.created_at,
            SERIES.c.alias_hardcover_ids,
            SERIES.c.owner_named_at,
            SERIES.c.not_a_series_at,
            SERIES.c.merged_series_ids,
        ),
        "links": select(
            WORK_SERIES.c.work_id,
            WORK_SERIES.c.series_id,
            WORK_SERIES.c.position,
            WORK_SERIES.c.position_end,
            WORK_SERIES.c.position_text,
            WORK_SERIES.c.is_compilation,
            WORK_SERIES.c.source,
            WORK_SERIES.c.agreed_with,
        ),
    }


def notes_statement():
    """Each work's stored style-scout note (model text; a cross-check in the report only)."""
    return select(StyleScoutRecord.work_id, StyleScoutRecord.research_note).where(
        StyleScoutRecord.work_id.is_not(None), StyleScoutRecord.research_note.is_not(None)
    )


def load_catalog(session: Session) -> Catalog:
    """Read the rows a plan is made from."""
    statements = catalog_statements()
    authors: dict[str, list[str]] = defaultdict(list)
    for row in session.execute(statements["authors"]):
        if isinstance(row.name, str) and row.name.strip():
            authors[str(row.work_id)].append(row.name)
    works = {
        str(row.id): WorkRow(row.title or "", tuple(sorted(set(authors[str(row.id)]))))
        for row in session.execute(statements["works"])
    }
    series = tuple(
        SeriesRow(
            id=row.id,
            name=row.name,
            match_key=row.match_key,
            alias_keys=tuple(row.alias_keys or ()),
            hardcover_series_id=row.hardcover_series_id,
            author_keys=frozenset(),
            created_at=row.created_at,
            alias_hardcover_ids=tuple(row.alias_hardcover_ids or ()),
            owner_named=row.owner_named_at is not None,
            not_a_series=row.not_a_series_at is not None,
            merged_ids=tuple(row.merged_series_ids or ()),
        )
        for row in session.execute(statements["series"])
    )
    links: dict[str, list[LinkRow]] = defaultdict(list)
    for row in session.execute(statements["links"]):
        links[str(row.work_id)].append(
            LinkRow(
                row.series_id,
                row.position,
                row.position_end,
                row.position_text,
                bool(row.is_compilation),
                row.source,
                row.agreed_with,
            )
        )
    return Catalog(works, series, {work_id: tuple(found) for work_id, found in links.items()})


def load_notes(session: Session) -> dict[str, NoteSeries]:
    """What each work's stored style-scout note says of its series, where it says anything."""
    from agentic_librarian.style_vocab.research import parse_identity_facts

    out: dict[str, NoteSeries] = {}
    for row in session.execute(notes_statement()):
        facts = parse_identity_facts(row.research_note)
        if facts.series_stated:
            out[str(row.work_id)] = NoteSeries(facts.series, names.to_position(facts.position))
    return out


def _require_schema(session: Session, outcome: str) -> None:
    """This tool runs at head (it is no migration gate): the series tables and the rulings
    columns must both be there.

    Raises:
        RepairRefusedError: Either is missing; the message names the migration.
    """
    if not service.tables_exist(session):
        raise RepairRefusedError(
            f"the series tables do not exist (migration {service.MIGRATION} is not applied); {outcome}"
        )
    if not service.ruling_columns_exist(session):
        raise RepairRefusedError(
            f"the series rulings columns do not exist (migration {service.RULINGS_MIGRATION} is not applied); {outcome}"
        )


def build_plan(session: Session, inputs: PlanInputs) -> Plan:
    """Plan from the database as this session sees it."""
    return plan_backfill(load_catalog(session), inputs)


def _one(changed: int, token: Token) -> None:
    if changed != 1:
        raise RepairRefusedError(f"{list(token)} changed {changed} rows, not 1; rolled back, nothing was changed")


def _execute_step(session: Session, token: Token, payload: Any) -> None:
    """One correction or ruling operation, through the series tables' only writer; each
    statement must change exactly the one row it names."""
    kind = token[0]
    if kind in (REMOVE_LINK, UNLINK_NOT_A_SERIES, MERGE_DROP_LINK):
        _one(service.delete_link(session, work_id=UUID(token[1]), series_id=UUID(token[2])), token)
    elif kind == CORRECT_LINK:
        _one(service.correct_link(session, UUID(token[1]), UUID(token[2]), payload), token)
    elif kind == ADD_OPERATOR_LINK:
        _one(service.add_link(session, UUID(token[1]), UUID(token[2]), payload), token)
    elif kind == CREATE_RULED_SERIES:
        row: SeriesRow = payload
        _one(service.create_ruled_series(session, row.id, row.name, row.match_key, row.hardcover_series_id), token)
    elif kind == NAME_SERIES:
        old, named = payload
        changed = service.rename_series(
            session,
            named.id,
            was=(old.name, old.match_key),
            name=named.name,
            match_key=named.match_key,
            alias_keys=named.alias_keys,
        )
        _one(changed, token)
    elif kind in (MERGE_MOVE_LINK, MERGE_REPLACE_LINK):
        work_id, loser_id, survivor_id = UUID(token[1]), UUID(token[2]), UUID(token[3])
        if kind == MERGE_REPLACE_LINK:
            _one(service.delete_link(session, work_id=work_id, series_id=survivor_id), token)
        _one(service.repoint_link(session, work_id=work_id, from_series=loser_id, to_series=survivor_id), token)
    elif kind == MERGE_SERIES:
        loser, survivor, after = payload
        # The merged row first: the survivor may take its Hardcover id, which is unique.
        _one(service.delete_series(session, loser.id), token)
        changed = service.absorb_series(
            session,
            survivor.id,
            was_hardcover_series_id=survivor.hardcover_series_id,
            hardcover_series_id=after.hardcover_series_id,
            alias_keys=after.alias_keys,
            alias_hardcover_ids=after.alias_hardcover_ids,
            merged_series_ids=after.merged_ids,
        )
        _one(changed, token)
    elif kind == NOT_A_SERIES:
        _one(service.mark_not_a_series(session, UUID(token[1])), token)
    elif kind == RESTORE_SERIES:
        _one(service.restore_series(session, UUID(token[1])), token)
    else:  # pragma: no cover - every planned step is one of the above
        raise RepairRefusedError(f"{list(token)} is not an operation this tool executes; nothing was changed")


def execute_plan(session: Session, plan: Plan) -> dict[str, int]:
    """Carry out a plan in the caller's transaction through the series tables' only writer:
    the corrections one row at a time, in the plan's order, then every work's writes kind by
    kind (`service.apply_planned_writes`), compared with the plan on the TOTAL of each kind.
    The caller commits.

    Returns:
        How many of each operation ran.

    Raises:
        RepairRefusedError: A statement did not change exactly the rows its operation names.
    """
    for token, payload in plan.correction_steps:
        _execute_step(session, token, payload)
    if plan.writes:
        # Every work's operations in a few statements (`service.apply_planned_writes`): the
        # tables are locked against writers for as long as this takes.
        planned = [op for _work_id, operations in plan.writes for op in operations]
        expected = service.WriteResult(
            series_created=sum(isinstance(op, CreateSeries) for op in planned),
            series_adopted=sum(isinstance(op, AdoptSeries) for op in planned),
            links_added=sum(isinstance(op, AddLink) for op in planned),
            links_upgraded=sum(isinstance(op, service.UpgradeLink) for op in planned),
        )
        done = service.apply_planned_writes(
            session, [(UUID(work_id), operations) for work_id, operations in plan.writes]
        )
        if done != expected:
            raise RepairRefusedError(
                f"the writes did {done}, not the planned {expected}; rolled back, nothing was changed"
            )
    return plan.counts()


def apply_report(session: Session, report: Report) -> tuple[Plan, dict[str, int]]:
    """Apply exactly the reviewed operations, or refuse. The caller commits on return.

    Raises:
        RepairRefusedError: Another apply of this tool is running; the series tables do not
            exist or could not be locked in time; or the plan made now differs from the
            report (`DriftError`). Nothing was changed.
    """
    if session.get_bind().dialect.name != "postgresql":
        raise RepairRefusedError("this tool only runs against PostgreSQL")
    # Before any lock: the first use of the author fold imports the enrichment package, which
    # takes seconds, and those seconds must not be spent holding the tables.
    service.author_keys(())
    session.execute(LOCK_TIMEOUT)
    session.execute(IDLE_TIMEOUT)
    if not session.execute(TOOL_LOCK, {"namespace": LOCK_NAMESPACE}).scalar():
        raise RepairRefusedError("another series links backfill apply is running; nothing was changed")
    _require_schema(session, "nothing was changed")
    try:
        # Lock, then plan, then write: a link stored while this waits is seen by the plan.
        session.execute(LOCK_TABLES)
    except OperationalError as error:
        raise RepairRefusedError(f"could not take the locks in time; nothing was changed: {error.orig}") from error
    try:
        plan = build_plan(session, report.inputs)
    except PlanError as error:
        raise RepairRefusedError(f"the database has drifted from the report; nothing was changed: {error}") from error
    fresh, reviewed = set(plan.operations()), set(report.operations)
    if fresh != reviewed:
        raise DriftError(sorted(fresh - reviewed), sorted(reviewed - fresh))
    return plan, execute_plan(session, plan)


# --- CLI ----------------------------------------------------------------------------------------------


_HARDCOVER_NUMBER = re.compile(r"[0-9]+")
# Hardcover's series ids are Postgres integers.
_MAX_HARDCOVER_ID = 2**31 - 1
RULING_FORMS = (
    f"'{LINK_RULING} <work_id> <hardcover:ID or -> <place> <series name>', "
    f"'{NAME_RULING} <series_id or hardcover:ID> <series name>', "
    f"'{MERGE_RULING} <series_id or hardcover:ID> {INTO} <series_id or hardcover:ID>', "
    f"'{NOT_A_SERIES_RULING} <series_id or hardcover:ID>' or '{RESTORE_RULING} <series_id or hardcover:ID>'"
)


def _hardcover_ref(text: str, line: str) -> str:
    """``hardcover:<id>``, normalised; a bare number is refused (it reads like a position)."""
    digits = text[len(HARDCOVER_REF) :] if text.lower().startswith(HARDCOVER_REF) else None
    if digits is None or not _HARDCOVER_NUMBER.fullmatch(digits) or not 1 <= int(digits) <= _MAX_HARDCOVER_ID:
        raise PlanError(f"ruling line {line!r}: {text!r} is not hardcover:<a Hardcover series id>")
    return f"{HARDCOVER_REF}{int(digits)}"


def _series_ref(text: str, line: str) -> str:
    """A series row named in a ruling: its id, or ``hardcover:<id>``."""
    if text.lower().startswith(HARDCOVER_REF):
        return _hardcover_ref(text, line)
    return canonical(text, f"ruling line {line!r}: the series")


def _ruling_line(line: str, fields: list[str]) -> Ruling:
    kind = fields[0].lower()
    if kind == LINK_RULING and len(fields) >= 5:
        series = NO_SERIES_ID if fields[2] == NO_SERIES_ID else _hardcover_ref(fields[2], line)
        _place_of(fields[3], f"ruling line {line!r}")
        return Ruling(LINK_RULING, series, canonical(fields[1], line), fields[3], " ".join(fields[4:]))
    if kind == NAME_RULING and len(fields) >= 3:
        return Ruling(NAME_RULING, _series_ref(fields[1], line), name=" ".join(fields[2:]))
    if kind == MERGE_RULING and len(fields) == 4 and fields[2].lower() == INTO:
        ruling = Ruling(MERGE_RULING, _series_ref(fields[1], line), into=_series_ref(fields[3], line))
        if ruling.series == ruling.into:
            raise PlanError(f"ruling line {line!r}: a row cannot be merged into itself")
        return ruling
    if kind in (NOT_A_SERIES_RULING, RESTORE_RULING) and len(fields) == 2:
        return Ruling(kind, _series_ref(fields[1], line))
    raise PlanError(
        f"line is not a correction ('{SET} <work_id> <series_id> <place> [{COMPILATION}]' or '{REMOVE} <work_id> "
        f"<series_id>') nor a ruling ({RULING_FORMS}): {line!r}"
    )


def _correction_line(line: str, fields: list[str]) -> Correction:
    action = fields[0].lower()
    if action == REMOVE and len(fields) == 3:
        return Correction(REMOVE, canonical(fields[1], line), canonical(fields[2], line))
    compilation = len(fields) == 5 and fields[4].lower() == COMPILATION
    if action != SET or not (len(fields) == 4 or compilation):
        raise PlanError(
            f"correction line is not '{SET} <work_id> <series_id> <place> [{COMPILATION}]' or "
            f"'{REMOVE} <work_id> <series_id>': {line!r}"
        )
    place = fields[3]
    if not (place == "-" or _PLACE_SINGLE.match(place) or _PLACE_RANGE.match(place)):
        raise PlanError(f"correction line {line!r}: the place must be a number, a range (1-3) or -")
    return Correction(
        SET,
        canonical(fields[1], line),
        canonical(fields[2], line),
        place,
        compilation or bool(_PLACE_RANGE.match(place)),
    )


def parse_operator_file(content: str) -> tuple[tuple[Correction, ...], tuple[Ruling, ...]]:
    """The corrections file: corrections and the owner's rulings, one per line; blank lines
    and ``#`` comments ignored (so a series name cannot hold a ``#``). A name is the rest of
    its line, its words joined by one space.

        set <work_id> <series_id> <place> [compilation]
        remove <work_id> <series_id>
        link <work_id> <hardcover:ID | -> <place> <series name>
        name <series_id | hardcover:ID> <series name>
        merge <series_id | hardcover:ID> into <series_id | hardcover:ID>
        not_a_series <series_id | hardcover:ID>
        restore <series_id | hardcover:ID>

    Raises:
        PlanError: A line that is none of these, or a line said twice.
    """
    corrections: list[Correction] = []
    rulings: list[Ruling] = []
    for line in input_lines(content):
        fields = line.split()
        if fields[0].lower() in (SET, REMOVE):
            corrections.append(_correction_line(line, fields))
        else:
            rulings.append(_ruling_line(line, fields))
    if len({(item.work_id, item.series_id) for item in corrections}) != len(corrections):
        raise PlanError("a work and series are listed more than once in the corrections file")
    if len(set(rulings)) != len(rulings):
        raise PlanError("a ruling is listed more than once in the corrections file")
    return tuple(corrections), tuple(rulings)


def parse_corrections_file(content: str) -> tuple[Correction, ...]:
    """The corrections of a file that holds no ruling (`parse_operator_file`).

    Raises:
        PlanError: A line is not a correction; a ruling is refused rather than dropped.
    """
    corrections, rulings = parse_operator_file(content)
    if rulings:
        raise PlanError(f"the file holds {len(rulings)} ruling(s); read it with parse_operator_file")
    return corrections


def format_summary(plan: Plan, database: str, run: Mapping[str, Any] | None) -> str:
    """The dry run's printed summary: counts only."""
    summary = summarize(plan, run=run)
    lines = [
        "Series links backfill (GH #300) - dry run (nothing was changed)",
        f"Database: {database}",
        f"Scope: {summary['scope']}",
    ]
    if run is not None:
        lines.append(f"Corrections file: {run['corrections_file'] or 'none (--no-corrections)'}")
        lines.append(
            f"Requests this run: Hardcover {run['hardcover_requests']}, Open Library {run['open_library_requests']}; "
            f"answers reused from the checkpoint: {run['answers_reused']}; asked again because they predate the "
            f"current Hardcover lookup: {run.get('answers_asked_again_older_lookup', 0)}"
        )
    lines.append(f"Works asked about: {summary['works_asked']}; Hardcover answers {summary['hardcover_answers']}")
    lines.append("Works by class:")
    lines += [f"  {name}: {count}" for name, count in summary["works_by_class"].items() if count]
    lines.append(f"Disputes by outcome: {summary['disputes_by_outcome'] or 'none'}")
    lines.append("Operations:")
    lines += [f"  {name}: {count}" for name, count in summary["by_operation"].items() if count]
    lines.append("Report only (not applied):")
    lines += [f"  {name}: {count}" for name, count in summary["report_only"].items() if count]
    lines.append(f"After the apply: {summary['after_apply']}")
    if (early := summary["before_a_full_run"]) is not None:
        lines.append(f"Safe to apply before a full run: {'yes' if early['safe_to_apply'] else 'NO'} ({early['why']})")
    return "\n".join(lines)


def _hardcover_scout():
    from agentic_librarian.scouts.metadata_scout import HardcoverScout

    scout = HardcoverScout()
    if not scout.api_key:
        raise RepairRefusedError("HARDCOVER_API_KEY is not set; the backfill cannot ask Hardcover")
    return scout


def _open_library_scout():
    return open_library.OpenLibraryScout()


def _collect_answers(catalog: Catalog, args: argparse.Namespace, database: str) -> tuple[tuple[Answer, ...], dict]:
    """Ask the sources about every work in scope that has no kept answer. No session is open."""
    hardcover_scout, open_library_scout = _hardcover_scout(), _open_library_scout()
    checkpoint = Checkpoint.open(args.checkpoint, database, accept_database=args.accept_checkpoint_database)
    if checkpoint.database != database:
        print(f"NOTE: using answers kept for {checkpoint.database} (--accept-checkpoint-database).")
    in_scope = sorted(work_id for work_id, work in catalog.works.items() if work.authors)
    if args.limit:
        in_scope = in_scope[: args.limit]
    older = sum(checkpoint.older_lookup(w, catalog.works[w]) for w in in_scope)
    todo = {w: catalog.works[w] for w in in_scope if checkpoint.hardcover(w, catalog.works[w]) is None}
    reused = len(in_scope) - len(todo)
    print(
        f"Hardcover: {len(todo)} works to ask about ({reused} answers kept in {checkpoint.path}; {older} kept "
        "answers predate the current Hardcover lookup and are asked again)"
    )
    asked = ask_hardcover(
        todo,
        hardcover_scout,
        on_answer=checkpoint.add_hardcover,
        interval=args.request_interval,
        max_requests=args.max_requests,
        stop_after_failures=args.stop_after_failures,
    )
    if asked.stopped:
        raise RepairRefusedError(
            f"the dry run stopped: {asked.stopped}. {asked.asked} works were asked about in this run "
            f"({asked.requests} requests) and every answer is kept in {checkpoint.path}; run the same command "
            "again to continue from there. No report was written."
        )
    kept = {w: checkpoint.hardcover_as_kept(w, catalog.works[w]) for w in in_scope}
    labels = {w: label_of(catalog, w, hardcover_links_of(answer)) for w, answer in kept.items() if answer is not None}
    disputed = {
        w: (catalog.works[w], answer)
        for w, answer in kept.items()
        if answer is not None and answer.status == FOUND and is_disputed(labels[w], answer)
    }
    todo_open_library = {
        w: pair for w, pair in disputed.items() if checkpoint.open_library(w, *pair, labels[w]) is None
    }
    print(
        f"{len(disputed)} works carry a label that disagrees with Hardcover; Open Library is asked about "
        f"{len(todo_open_library)} of them (the rest are kept in the checkpoint)"
    )
    second = ask_open_library(
        todo_open_library, open_library_scout, on_answer=checkpoint.add_open_library, labels=labels
    )
    if second.stopped:
        print(f"WARNING: {second.stopped}; the works not asked about stay 'not_settled' (report_only.not_settled).")
    answers = tuple(
        Answer(
            w,
            catalog.works[w].title,
            catalog.works[w].authors,
            answer,
            checkpoint.open_library_as_kept(w, catalog.works[w], answer) if w in disputed else None,
        )
        for w, answer in kept.items()
        if answer is not None
    )
    run = {
        "hardcover_requests": asked.requests,
        "open_library_requests": second.requests,
        "works_asked_this_run": asked.asked,
        "answers_reused": reused,
        "answers_asked_again_older_lookup": older,
        "checkpoint": str(checkpoint.path),
        "checkpoint_database": checkpoint.database,
        "request_interval": args.request_interval,
        "limit": args.limit,
        "corrections_file": args.corrections or None,
    }
    return answers, run


def _read(db_manager: DatabaseManager, *, with_notes: bool) -> tuple[Catalog, dict[str, NoteSeries]]:
    """Read the catalog in one REPEATABLE READ, READ ONLY transaction, closed on return."""
    with db_manager.get_session() as session:
        session.execute(READ_ONLY_SNAPSHOT)
        if session.execute(TRANSACTION_READ_ONLY).scalar() != "on":
            raise RepairRefusedError("the dry-run transaction is not READ ONLY; nothing was read")
        _require_schema(session, "nothing was read")
        catalog = load_catalog(session)
        notes = load_notes(session) if with_notes else {}
        session.rollback()
    return catalog, notes


def check_operator_file(
    catalog: Catalog, corrections: Sequence[Correction], rulings: Sequence[Ruling], scope: str
) -> None:
    """Plan the corrections file's lines exactly as the run will (its scope, the same planner),
    against the catalog as read before any source is asked. Pure and quick.

    Raises:
        PlanError: A line the run would refuse.
    """
    plan_backfill(catalog, PlanInputs((), tuple(corrections), scope, tuple(rulings)))


def _dry_run(db_manager: DatabaseManager, args: argparse.Namespace) -> None:
    corrections, rulings = (
        parse_operator_file(read_text(args.corrections, "corrections file")) if args.corrections else ((), ())
    )
    where = location(args.report)
    target = report_store.parse_location(where)
    if isinstance(target, Path) and target.exists():
        # Found out now, not after the sources were asked (the write itself never overwrites).
        raise RepairRefusedError(f"{target} already exists; choose a new report name (reports are never overwritten)")
    database = database_label(db_manager.engine)
    scope = CORRECTIONS_ONLY if args.corrections_only else LINKS
    catalog, notes = _read(db_manager, with_notes=False)
    # A corrections file that cannot be planned refuses now, not after the sources were asked.
    check_operator_file(catalog, corrections, rulings, scope)
    # From here until the sources have answered no session is open (ADR-059).
    answers: tuple[Answer, ...] = ()
    run = None
    if scope == LINKS:
        answers, run = _collect_answers(catalog, args, database)
        # Asking takes the better part of an hour, and books are added meanwhile. The plan is
        # made from the catalog as it is NOW: a work that changed since it was asked about is
        # stale, and a series a new book stored in the meantime is linked to, not created.
        catalog, notes = _read(db_manager, with_notes=True)
        failed = [answer for answer in answers if answer.hardcover.status == FAILED]
        if len(failed) > args.allow_failed:
            raise RepairRefusedError(
                f"Hardcover failed for {len(failed)} of {len(answers)} works; no report was written. First failure: "
                f"{failed[0].hardcover.detail}. Check HARDCOVER_API_KEY and Hardcover's status, then run the same "
                "command again: only the failed works are asked about (--allow-failed N plans anyway, listing "
                "them under report_only.hardcover_failed)."
            )
        if failed:
            print(f"WARNING: Hardcover failed for {len(failed)} works; nothing is planned for them.")
    plan = plan_backfill(catalog, PlanInputs(answers, corrections, scope, rulings), notes=notes)
    data = serialize_report(plan, generated_at=datetime.now(UTC).isoformat(), database=database, run=run).encode(
        "utf-8"
    )
    try:
        report_store.create(where, data)
    except report_store.ReportStoreError as error:
        raise RepairRefusedError(str(error)) from error
    print(format_summary(plan, database, run))
    print(f"Report written to: {where}")
    print(f"Report SHA-256: {report_store.sha256(data)}")
    print(
        "Review it, then apply exactly this report with: --apply --report <that location> --expect-report-sha256 <that SHA-256>"
    )


def _apply(db_manager: DatabaseManager, args: argparse.Namespace) -> None:
    if not args.expect_report_sha256:
        raise RepairRefusedError("--apply needs --expect-report-sha256 <the approved report's SHA-256>")
    where = location(args.report)
    try:
        data = report_store.read(where)
    except report_store.ReportStoreError as error:
        raise ReportError(f"cannot read the report at {where}: {error}") from error
    sha = report_store.sha256(data)
    print(f"Report: {where}  SHA-256 {sha}")
    check_report_pin(sha, args.expect_report_sha256)
    try:
        report = parse_report(data.decode("utf-8"))
    except UnicodeDecodeError as error:
        raise ReportError(f"the report is not UTF-8 text ({error})") from error
    target = database_label(db_manager.engine)
    print(f"Series links backfill - apply ({len(report.operations)} operations in the report)")
    print(f"Database: {target}")
    print(f"Report generated at {report.generated_at} against {report.database}")
    if report.database != target:
        if args.accept_report_database != report.database:
            raise RepairRefusedError(
                f"the report was generated against {report.database}, not {target}; nothing was changed. If that "
                f"is this database through another address, pass --accept-report-database '{report.database}'"
            )
        print(f"NOTE: applying a report generated against {report.database} (--accept-report-database).")
    with db_manager.get_session() as session:
        _plan, counts = apply_report(session, report)
    print("APPLIED:")
    for name, count in counts.items():
        if count:
            print(f"  {name}: {count}")


def build_parser() -> argparse.ArgumentParser:
    """The command line."""
    parser = argparse.ArgumentParser(
        description="GH #300: give existing works their series links from Hardcover and their title's label "
        "(Open Library settles a disagreement), and correct one work's link. Dry run by default."
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Write the report; change nothing (the default).")
    mode.add_argument("--apply", action="store_true", help="Apply exactly the operations in --report.")
    parser.add_argument(
        "--report",
        required=True,
        help="A local path or gs://bucket/object. Dry run: the report to create (never overwritten). Apply: the "
        "reviewed report.",
    )
    parser.add_argument(
        "--checkpoint",
        help="Dry run (required unless --corrections-only): a local JSON-lines file the fetched answers are "
        "appended to. Run again with the same file to continue a run that stopped.",
    )
    parser.add_argument(
        "--accept-checkpoint-database",
        help="Dry run: the 'database' in the checkpoint's first line, when its answers were fetched against a "
        "copy of this database (a rehearsal). An answer is used only for a work with the same id, title and "
        "Author credits.",
    )
    parser.add_argument(
        "--corrections",
        help="Dry run: the corrections file (local or gs://): 'set <work_id> <series_id> <place> [compilation]' "
        "and 'remove <work_id> <series_id>' lines, and the owner's rulings: 'link <work_id> <hardcover:ID|-> "
        "<place> <name>', 'name <series> <name>', 'merge <series> into <series>', 'not_a_series <series>', "
        "'restore <series>' (a series is its row id or hardcover:ID).",
    )
    parser.add_argument(
        "--no-corrections",
        action="store_true",
        help="Dry run: say that there is no corrections file. A links dry run needs this or --corrections: a "
        "link the file removed is planned again by a run that is not given the file.",
    )
    parser.add_argument(
        "--corrections-only",
        action="store_true",
        help="Dry run: plan only the corrections and rulings; ask no source and plan no other link.",
    )
    parser.add_argument(
        "--request-interval",
        type=float,
        default=DEFAULT_REQUEST_INTERVAL,
        help=f"Dry run: least seconds between two Hardcover requests (default {DEFAULT_REQUEST_INTERVAL}).",
    )
    parser.add_argument(
        "--max-requests",
        type=int,
        default=DEFAULT_MAX_REQUESTS,
        help=f"Dry run: stop before passing this many Hardcover requests in one run (default {DEFAULT_MAX_REQUESTS}).",
    )
    parser.add_argument(
        "--stop-after-failures",
        type=int,
        default=DEFAULT_STOP_AFTER_FAILURES,
        help=f"Dry run: stop after Hardcover failed for this many works in a row (default {DEFAULT_STOP_AFTER_FAILURES}).",
    )
    parser.add_argument("--limit", type=int, help="Dry run: only the first N works, in id order (a trial).")
    parser.add_argument(
        "--allow-failed",
        type=int,
        default=0,
        help="Dry run: write the report even if Hardcover failed for up to N works (default 0: any failure refuses).",
    )
    parser.add_argument(
        "--expect-report-sha256",
        help="Apply (required): refuse unless the report's bytes have this SHA-256 (the dry run prints it).",
    )
    parser.add_argument(
        "--accept-report-database",
        help="Apply: the report's 'database' value, when that is this database reached another way.",
    )
    return parser


def _check_arguments(args: argparse.Namespace) -> None:
    if args.apply:
        if (
            args.checkpoint
            or args.accept_checkpoint_database
            or args.corrections
            or args.no_corrections
            or args.corrections_only
            or args.limit
            or args.allow_failed
        ):
            raise RepairRefusedError(
                "--checkpoint, --accept-checkpoint-database, --corrections, --no-corrections, --corrections-only, "
                "--limit and --allow-failed are dry-run inputs; an apply uses what is recorded in the report"
            )
        return
    if args.corrections and args.no_corrections:
        raise RepairRefusedError("give --corrections <file> or --no-corrections, not both")
    if args.expect_report_sha256 or args.accept_report_database:
        raise RepairRefusedError("--expect-report-sha256 and --accept-report-database are for --apply only")
    if args.corrections_only:
        if not args.corrections:
            raise RepairRefusedError("--corrections-only needs --corrections <file>")
        if args.checkpoint or args.accept_checkpoint_database or args.limit or args.allow_failed:
            raise RepairRefusedError(
                "--corrections-only asks no source: --checkpoint, --limit and --allow-failed do not apply"
            )
        return
    if not args.corrections and not args.no_corrections:
        # A removal is recorded only in the corrections file. Without the file every link it
        # removed is planned again, among a thousand others; so the operator says which it is.
        raise RepairRefusedError(
            "a links dry run needs --corrections <file> or --no-corrections: a link the file removed is planned "
            "again by a run that is not given the file (say --no-corrections only when no corrections file exists)"
        )
    if not args.checkpoint:
        raise RepairRefusedError(
            "a dry run that asks the sources needs --checkpoint <local file>, so a run that stops keeps its answers"
        )
    if (
        args.request_interval < 0
        or args.allow_failed < 0
        or args.max_requests < 1
        or args.stop_after_failures < 1
        or (args.limit is not None and args.limit < 1)
    ):
        raise RepairRefusedError(
            "--request-interval and --allow-failed must be >= 0, and --max-requests, --stop-after-failures and "
            "--limit >= 1"
        )


def main(argv: list[str] | None = None) -> int:
    """Operator entry point.

    Returns:
        0 when the run did what was asked, 1 when it refused (nothing was changed).
    """
    args = build_parser().parse_args(argv)
    db_manager = DatabaseManager()
    try:
        if db_manager.engine.dialect.name != "postgresql":
            raise RepairRefusedError("this tool only runs against PostgreSQL")
        _check_arguments(args)
        if args.apply:
            _apply(db_manager, args)
        else:
            _dry_run(db_manager, args)
    except RepairRefusedError as refusal:
        print(f"REFUSED: {refusal}")
        return 1
    except DBAPIError as error:
        # A deadlock abort, a lock timeout mid-apply or a foreign key that points at a row
        # that is gone: the session rolled the whole transaction back before this point.
        print(f"REFUSED: the database rejected the run and it was rolled back; nothing was changed: {error.orig}")
        return 1
    finally:
        db_manager.engine.dispose()
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main(sys.argv[1:]))
