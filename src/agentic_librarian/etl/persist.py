"""Shared persistence for an enriched book row. Used by the Flow-1 ETL asset
(`vectorized_tropes`) and the recommendation enrichment tool (`enrich_and_persist_work`),
so both paths build the catalog identically (DRY)."""

from __future__ import annotations

import logging
import unicodedata
from collections.abc import Iterable
from uuid import UUID

import pandas as pd
from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError, SAWarning, SQLAlchemyError
from sqlalchemy.orm import Session

from agentic_librarian.core.formats import require_format
from agentic_librarian.core.publication_dates import plausible_edition_date, plausible_publication_year
from agentic_librarian.core.titles import without_invisible
from agentic_librarian.core.user_context import get_required_user_id
from agentic_librarian.db.get_or_create import get_or_create, insert_or_requery
from agentic_librarian.db.models import (
    Author,
    Edition,
    Narrator,
    ReadingHistory,
    Trope,
    Work,
    WorkContributor,
    WorkTrope,
)
from agentic_librarian.etl.contributor_dedup import norm_name
from agentic_librarian.etl.tag_cleaning import clean_genres, clean_moods, clean_trope_name
from agentic_librarian.etl.trope_predicate import is_fallback_trope_name
from agentic_librarian.scouts.narrators import MODEL, is_placeholder_narrator, name_words, same_person_id
from agentic_librarian.scouts.trope_manager import TropeManager
from agentic_librarian.series import service as series_service

logger = logging.getLogger(__name__)


def _name_parts(name: str) -> list[str]:
    """A name's words as written: cut at whitespace and punctuation, and nothing else changed.
    No accent or mark is removed (in many scripts the mark is part of the letter)."""
    parts: list[str] = []
    word: list[str] = []
    for ch in unicodedata.normalize("NFKC", name):
        if ch.isspace() or unicodedata.category(ch)[0] in "PZC":
            if word:
                parts.append("".join(word))
                word = []
        else:
            word.append(ch)
    if word:
        parts.append("".join(word))
    return parts


def same_author_spelling(a: str, b: str) -> bool:
    """Whether two author names are one spelling written with other spacing or punctuation.

    The rule by which persist credits a new book to an existing author row (GH #285). It is
    deliberately narrower than the catalog lookup's author fold (`two_phase._author_key`),
    which also needs the title to match: this one shares a row on the name alone, with no
    review (PR #306 review).

    - The letters, in order, are equal once case, spacing and punctuation are set aside. No
      accent or mark is removed: "Renée" is not "Renee" here, and names in scripts where a
      mark is part of the word never collapse.
    - Where one name writes as one word what the other writes as several, and one of those
      several is a single letter, the one word must be written entirely in capitals in a
      name that also holds a lower-case letter: "CG Drews" is "C.G. Drews" and "TL Greylock"
      is "T. L. Greylock", but "Jo Walton" is not "J. O. Walton", nor "Ali Smith" "A. Li
      Smith", nor "Al Ewing" "A.L. Ewing". A name written all in capitals shows no initials:
      "JO WALTON" is not "J. O. Walton", and "HOMER" is not "H. Omer". Words of several
      letters may be written together or apart ("LeGuin" / "Le Guin", "McCarthy" / "Mc
      Carthy").
    - Letters regrouped across a word boundary are another name ("Ab Cole" / "A Bcole").

    Residuals: initials in a name written all in capitals are not recognised ("CG DREWS"
    beside "C.G. Drews" is a second row, as before this rule existed); the reviewed author
    repair merges those. And it cannot tell apart two different people whose names are the
    same letters ("LJ Andrews" and another "L. J. Andrews"). No rule on names can.
    """
    parts_a, parts_b = _name_parts(a), _name_parts(b)
    if not parts_a or not parts_b:
        return False
    folded_a, folded_b = [part.casefold() for part in parts_a], [part.casefold() for part in parts_b]
    if "".join(folded_a) != "".join(folded_b):
        return False
    i = j = 0
    while i < len(parts_a) and j < len(parts_b):
        if folded_a[i] == folded_b[j]:
            i, j = i + 1, j + 1
            continue
        # One side writes as one word what the other writes as several.
        if len(folded_a[i]) > len(folded_b[j]):
            one, written_in, several_from, folded_several = parts_a[i], a, parts_b, folded_b
            start, target = j, folded_a[i]
        else:
            one, written_in, several_from, folded_several = parts_b[j], b, parts_a, folded_a
            start, target = i, folded_b[j]
        end, joined = start, ""
        while end < len(folded_several) and len(joined) < len(target):
            joined += folded_several[end]
            end += 1
        if joined != target:
            return False
        # Capitals mark initials only where the name also uses lower case: in "JO WALTON"
        # they mark nothing, and "JO" is as likely the word "Jo".
        shows_initials = one.isupper() and any(letter.islower() for letter in written_in)
        if any(len(piece) == 1 for piece in several_from[start:end]) and not shows_initials:
            return False
        if several_from is parts_b:
            i, j = i + 1, end
        else:
            i, j = end, j + 1
    return i == len(parts_a) and j == len(parts_b)


def _one_author_spelled_like(name: str, rows: Iterable) -> UUID | None:
    """The id of the ONE stored author whose name is `name` in another spacing or punctuation
    (`same_author_spelling`), or None when no row or more than one row answers to it. Never a
    guess between two rows: which of "C.G. Drews" and "CG Drews" a third spelling belongs to
    is the reviewed author repair's decision (ADR-082)."""
    matches = [row.id for row in rows if same_author_spelling(name, row.name)]
    return matches[0] if len(matches) == 1 else None


def find_person(session: Session, model: type[Author] | type[Narrator], name: str, *, same_person: bool = False):
    """The stored Author or Narrator row `name` names, or None.

    First the same name ignoring case (the `uq_*_name_lower` key, so a casing variant reuses
    the row). On a miss:

    - Narrators with `same_person` (GH #236): every stored name's words are compared in order,
      ignoring case, accents and punctuation, so "Kobna Holdbrook Smith" reuses "Kobna
      Holdbrook-Smith" (`narrators.same_person_id`). No looser rule: this attaches a credit
      with no review, so a different word count or word order ("R. R. Smith" / "R. Smith",
      "Lee James" / "James Lee") is a different narrator here; the reviewed narrator repair
      decides those.
    - Authors (GH #285; ADR-082 as amended): the one stored row whose name is the same
      spelling in another spacing or punctuation (`same_author_spelling`), so a new book by
      "CG Drews" is credited to the existing "C.G. Drews" instead of a second row. With no
      such row, or with several, the answer is None and the caller creates a row as before
      (`_one_author_spelled_like`). The rule is asked for EVERY contributor of every row
      persist writes, whatever the role (an illustrator or a translator too) and whatever the
      path (chat, the import, the deep pass, the ETL asset), and the row it picks is the one
      whose works feed that author's blended style profile.

    The miss reads (id, name) of the whole table rather than narrowing in SQL: the tables hold
    hundreds of rows, and a narrowing by last word or prefix would miss the variants the rules
    treat as one name ("José García" / "Jose Garcia" for narrators, "LeGuin" / "Le Guin").

    Residuals of the author rule: two different people whose names are the same letters
    share a row from the second one's first book on, with no review; a variant the rule does
    not take ("Jo Walton" beside "J. O. Walton", an accent, initials in a name written all in
    capitals) still makes a second row; and
    two concurrent first inserts of two spellings of one new author still make two rows (the
    unique index is on `lower(name)`).
    """
    found = session.query(model).filter(func.lower(model.name) == name.lower()).first()
    if found is not None:
        return found
    if model is Author:
        match = _one_author_spelled_like(name, session.execute(select(model.id, model.name)))
    elif same_person:
        rows = session.execute(select(model.id, model.name))
        match = same_person_id(name, ((row.id, row.name) for row in rows))
    else:
        return None
    return session.get(model, match) if match is not None else None


def merge_edition_and_narrators(
    session,
    *,
    work_id,
    fmt,
    isbn_13=None,
    page_count=None,
    audio_minutes=None,
    publication_date=None,
    narrator_names=None,
    narrator_source=None,
    apply_metadata=True,
    metadata_sources=None,
    work_title=None,
    fill_missing_publication_date=False,
):
    """Resolve narrators and get-or-create/merge the (work_id, fmt)
    Edition. Extracted from persist_enriched_work (history-format-edit spec) so the
    format-completion pass (two_phase.complete_edition) shares the exact same merge
    semantics. apply_metadata=False (persist's skip_enrichment rows) still merges
    narrators, mirroring the original gating. Returns the Edition, flushed when newly
    created so its id is populated for the caller.

    GH #81: an edition is only ever CREATED under one of the four formats. The exact string
    is looked up first so a pass that read its format off an existing edition (the deep pass,
    the completion pass) still updates that row while it carries a pre-cleanup spelling.
    When nothing matches, the format must be canonical or a known spelling of it.

    GH #193 (ADR-090): narrator_source is where the names came from (scouts/narrators.py).
    A model's names (narrators.MODEL) are added only to an edition that has no narrators, so
    a later deep pass never puts a model's guess beside a catalog's credit; any other source
    (a catalog, a reader's import) adds to them. Placeholder names ("Various", "Full Cast")
    are never stored.

    GH #241: a new edition's publication_date is stored only when it is a plausible edition
    date (core/publication_dates.py); otherwise the edition is created with no date and a
    warning names work_title, metadata_sources (the row's `source_priority`) and the value.

    GH #304: an EXISTING edition's publication_date is left alone unless the caller passes
    fill_missing_publication_date=True, and then only a missing one is filled, by the same
    plausibility rule and warning; a stored date is never replaced. Only the
    format-completion pass opts in: it always meets an edition that exists (created empty
    for a reader's format), so without this the date it fetched was never stored. The deep
    pass and the ETL do not opt in.

    Raises:
        UnknownFormatError: No edition has exactly this format and it is not one this catalog
            stores (including None). Raised before any narrator is touched."""
    edition = session.query(Edition).filter_by(work_id=work_id, format=fmt).first()
    if edition is None:
        canonical = require_format(fmt)
        if canonical != fmt:
            fmt = canonical
            edition = session.query(Edition).filter_by(work_id=work_id, format=fmt).first()

    # A row may carry narrator_names as NaN (float) — pandas fills the column with NaN for
    # rows that lack it. Coerce a non-list to empty so this never crashes.
    if not isinstance(narrator_names, list):
        narrator_names = []
    # Keep only real names: a malformed/NaN element would crash norm_name/.lower(), and a
    # placeholder is nobody.
    narrator_names = [n for n in narrator_names if not is_placeholder_narrator(n)]
    if narrator_source == MODEL and edition is not None and edition.narrators:
        narrator_names = []

    # One person once, by the same rule the lookup below uses (GH #236).
    seen_narr: set = set()
    deduped_names = []
    for n_name in narrator_names:
        k = name_words(n_name)
        if k not in seen_narr:
            seen_narr.add(k)
            deduped_names.append(n_name)
    narrator_names = deduped_names

    narrator_objs = []
    for n_name in narrator_names:
        narrator = find_person(session, Narrator, n_name, same_person=True)
        if not narrator:
            # GH #95: uq_narrators_name_lower — same case-insensitive requery pattern as Author.
            narrator, _created = insert_or_requery(
                session,
                Narrator(name=n_name),
                lambda n_name=n_name: find_person(session, Narrator, n_name, same_person=True),
            )
        if narrator not in narrator_objs:
            narrator_objs.append(narrator)

    if not edition:
        # GH #95: uq_editions_work_format backstops the SELECT-then-INSERT race above; a
        # concurrent persist for the same (work_id, format) recovers via requery instead of
        # a 500. narrators/other creation-only fields only apply on the winning insert — the
        # loser's edition is re-queried as-is and updated by the existing-edition branch on
        # its NEXT call (mirrors the pre-#95 eventual-consistency behavior).
        # work_id= (not work=) so the not-yet-added Edition never lands in work.editions via
        # the back_populates backref before session.add — that dangling membership is exactly
        # what trips "Object of type <Edition> not in session" as an SAWarning-promoted error.
        edition, _created = insert_or_requery(
            session,
            Edition(
                work_id=work_id,
                isbn_13=isbn_13,
                format=fmt,
                page_count=page_count,
                audio_minutes=audio_minutes,
                # Judged here, and below for an undated edition whose caller asked for a fill.
                publication_date=plausible_edition_date(publication_date, source=metadata_sources, title=work_title),
                narrators=narrator_objs,
            ),
            lambda: session.query(Edition).filter_by(work_id=work_id, format=fmt).first(),
        )
        session.flush()  # Ensure edition.id is populated for the caller's ReadingHistory check
    else:
        if apply_metadata:
            # Update existing edition if new metadata found. A stored publication_date is
            # never replaced; a missing one is filled only for a caller that asked (GH #304).
            edition.isbn_13 = isbn_13 or edition.isbn_13
            edition.page_count = page_count or edition.page_count
            edition.audio_minutes = audio_minutes or edition.audio_minutes
            if fill_missing_publication_date and edition.publication_date is None:
                edition.publication_date = plausible_edition_date(
                    publication_date, source=metadata_sources, title=work_title
                )
        if narrator_objs:
            edition.narrators = list(set(edition.narrators) | set(narrator_objs))

    return edition


def _safe_standardize(fn, *args, label: str, **kwargs):
    """Run a standardize_* embedding call, returning its Trope, or None on failure.
    An embedding API error (bad/transient key, 429/5xx) must skip that one vectorization,
    not abort the whole persist (REC-021/REC-023 degrade-gracefully pattern). Takes the
    callable + its args directly (not a lambda) so loop variables bind by value (avoids B023).

    Database errors are NOT skippable and propagate (GH #137). A server-side error raised
    outside a savepoint has already aborted the enclosing transaction, so "skip this item
    and carry on" cannot work: every later statement fails with PendingRollbackError, and
    swallowing the first one buries the real cause (a deadlock, a dropped connection, a
    constraint) under "embedding failed" warnings. Two kinds of SQLAlchemyError do leave
    the transaction usable and are re-raised anyway — one the trope insert's savepoint
    contained (a rejected value), and a client-side one that never reached the server (an
    unadaptable parameter). That fails a persist that could have skipped the item, in
    exchange for one rule with no cases to get wrong; callers must therefore validate
    scout values BEFORE they reach a query (see _valid_tropes)."""
    try:
        return fn(*args, **kwargs)
    except SQLAlchemyError:
        raise
    except Exception:  # noqa: BLE001 - any embedding/standardize failure degrades to skip-this-item
        logger.warning("skipping vectorization for %s (embedding/standardize failed)", label, exc_info=True)
        return None


def _lock_order(names):
    """Deterministic order for creating tropes (GH #137). A new trope's insert holds its
    unique-index entry until the transaction ends, so a second worker inserting the same
    name waits for the first. Two workers that each create the same two names in OPPOSITE
    orders therefore wait on each other — Postgres kills one as a deadlock. Sorting makes
    every persist acquire in one global order. It matters most for the genre/mood fallback
    tags, which arrive as a set whose iteration order differs per process."""
    return sorted(names, key=str)


def _valid_tropes(enriched_tropes: list) -> list[dict]:
    """Scout trope entries with a usable name, in creation order (see _lock_order). Scout
    output is unvalidated LLM JSON: a nested or blank trope_name must be dropped here,
    because as a query parameter it raises a database error that _safe_standardize will not
    swallow — one malformed entry would fail the whole persist on every retry."""
    valid = []
    for t_data in enriched_tropes:
        name = t_data.get("trope_name") if isinstance(t_data, dict) else None
        if isinstance(name, str) and name.strip():
            valid.append(t_data)
        else:
            logger.warning("skipping scout trope with unusable trope_name: %r", t_data)
    # Stable: entries with the same name keep their scout order.
    return sorted(valid, key=lambda t: t["trope_name"])


def _nan_to_none(value):
    """Coerce a pandas NaN/NaT scalar to None so it inserts as SQL NULL. Enrichment/CSV columns
    arrive via pandas, which fills missing scalars with NaN (a float); inserting that into a typed
    column (date/int) raises DatatypeMismatch. Real values — including strings — pass through, and a
    non-scalar (list/dict) is returned unchanged rather than raising on pd.isna."""
    try:
        return None if pd.isna(value) else value
    except (TypeError, ValueError):
        return value


def _nan_to_list(value):
    """Return value if it is a list, else [] — so an enrichment column that pandas filled with NaN
    (a float) or None doesn't crash downstream iteration/set() with 'float object is not iterable'."""
    return value if isinstance(value, list) else []


def collect_embedding_texts(row: dict) -> list[str]:
    """Every text persist_enriched_work will pass to standardize_trope for this row — trope
    names, plus the cleaned genre∪mood fallback tags IF (and only if) persist would actually fall back to them (no real
    enriched_tropes AND the caller hasn't opted out via write_fallback_tropes=False). Used to
    warm the get_cached_embedding LRU BEFORE a write session opens (GH #123) so the in-session
    standardize_* calls become cache hits instead of network embeds."""
    texts: list[str] = []

    enriched_tropes = _nan_to_list(row.get("enriched_tropes"))
    for t_data in enriched_tropes:
        name = t_data.get("trope_name")
        if isinstance(name, str) and name.strip():
            texts.append(name)

    if not enriched_tropes and row.get("write_fallback_tropes", True):
        genres = clean_genres(_nan_to_list(row.get("genres")))
        moods = clean_moods(_nan_to_list(row.get("moods")))
        for tag in set(genres) | set(moods):
            texts.extend(clean_trope_name(tag))

    return texts


def _store_series_links(session: Session, work: Work, row: dict) -> None:
    """Store the series links the row plans for its work (GH #300, ADR-104): `work_series`, a
    list the fast pass puts there (`two_phase._plan_series`). A row without it (the deep pass,
    the ETL, a NaN pandas filled in) stores nothing and touches nothing.

    The book's own pending rows are flushed FIRST, outside the `try`: `begin_nested()` would
    flush them itself before it issues the SAVEPOINT, and a flush error caught below would be
    logged as a series failure while the enclosing transaction was already rolled back (the
    caller would then meet PendingRollbackError instead of the cause; GH #137, PR #317
    review). A flush that fails is the book's failure and is raised as itself.

    The write then goes through the one writer (`series/service.py`) inside a SAVEPOINT, and
    nothing the WRITER raises leaves this function: the savepoint is rolled back, the failure
    is logged with its trace, and the book is persisted without its series. Series is an
    addition to a book, so a missing table (a deploy ahead of its migration, which the
    service also checks for and skips), a lost race or a fault in the writer must never fail
    the add or the enrichment that carries it. Unlike `_safe_standardize`, the savepoint
    makes this safe for database errors too: once it exists, the enclosing transaction stays
    usable. (If the SAVEPOINT statement itself fails, the connection is gone and the next
    statement of the caller says so.)

    The writer bounds how long its writes wait for a lock on the two tables
    (`series_service.SERIES_LOCK_WAIT`; the links backfill's apply locks them). A write that
    gives up is one WARNING naming the work, and the book is stored without its links.

    The one exception is an `SAWarning`: the test suite turns it into an error on purpose
    (CLAUDE.md, "warnings are errors"), and caught here it would become a log line no test
    fails on. It is raised. In production a warning is not an exception and never gets here."""
    links = row.get("work_series")
    if not isinstance(links, list | tuple) or not links:
        return
    session.flush()
    try:
        with session.begin_nested():
            series_service.write_work_links(session, work.id, list(links))
    except SAWarning:
        raise
    except OperationalError as error:
        if getattr(error.orig, "pgcode", None) != series_service.LOCK_NOT_AVAILABLE:
            logger.exception("series links not stored for work %s; the rest of the book is kept", work.id)
            return
        # Not a fault: the writer gave up waiting for a lock (the savepoint's rollback also
        # undid its lock timeout). One line, the work's id only. "Probably": the same code
        # is raised for the rarer wait behind another writer's uncommitted row of the series.
        logger.warning(
            "series links not stored for work %s: the series tables were locked for more than %s (probably "
            "a links backfill apply); the book is kept and the next links backfill links it",
            work.id,
            series_service.SERIES_LOCK_WAIT,
        )
    except Exception:  # noqa: BLE001 - see the docstring
        logger.exception("series links not stored for work %s; the rest of the book is kept", work.id)


def stored_form(title: str) -> str:
    """The title a new work is stored under: as written, less what cannot be seen (`core.titles`, ADR-129)."""
    return without_invisible(title)


def _store_bare_title(session: Session, work: Work, row: dict) -> None:
    """Drop the series label from a new work's title when the links just stored carry it (GH #300, ADR-129;
    `series.stored_title.shorten_new_title`). In a SAVEPOINT of its own, like the links, and nothing it raises
    fails the add: the book then keeps its title as written, which every reader of a title understands, and the
    retitle tool finds it (etl/retitle.py). An `SAWarning` is raised, as in `_store_series_links`."""
    links = row.get("work_series")
    if not isinstance(links, list | tuple) or not links:
        return
    # Imported here: it imports title_match, which imports two_phase, which imports this module.
    from agentic_librarian.series.stored_title import shorten_new_title

    try:
        with session.begin_nested():
            shorten_new_title(session, work)
    except SAWarning:
        raise
    except Exception:  # noqa: BLE001 - see the docstring
        logger.exception("work %s is stored with its title as written; the book is kept", work.id)


def _find_work(session: Session, row: dict) -> Work | None:
    """The stored work a row is about: the one with exactly its title and its first author, else the one the
    catalog lookup takes for it (`two_phase.find_existing_work`).

    The exact match alone is not enough since a stored title can lose its series label (ADR-129): a history
    file that is loaded again still has "Fourth Wing (The Empyrean, #1)", and a deep pass that was reading while
    the title was changed comes back with the old one. Each would make the book a second time. For a new book
    of the fast pass the lookup answers what it answered a moment ago, under the book's lock."""
    author = row.get("Author_1") or row.get("Author")
    # no_autoflush guards this query against autoflushing other pending session state (e.g. an Author added
    # earlier in this same call for a prior row in a batch import) mid-lookup.
    with session.no_autoflush:
        work = (
            session.query(Work)
            .join(WorkContributor)
            .join(Author)
            .filter(Work.title == row["Title"])
            .filter(Author.name == author)
            .first()
        )
        if work is not None or not isinstance(author, str):
            return work
        # Imported here: two_phase imports this module.
        from agentic_librarian.enrichment import two_phase

        work_id = two_phase.find_existing_work(session, row["Title"], author)
        return None if work_id is None else session.get(Work, work_id)


def persist_enriched_work(session: Session, row: dict, trope_manager: TropeManager) -> Work | None:
    """Create/Update the Work graph for one enriched row. Returns the Work, or None if the
    row has no contributors. Does NOT commit — the caller controls the transaction.

    A row that carries `work_series` also gets its series links stored (`_store_series_links`), and
    a work it creates then loses the series label those links carry (`_store_bare_title`).

    Style keys a row may still carry from before GH #72 (``author_style``, ``work_style``,
    ``narrator_styles``) are ignored: the legacy style tables are archived, and style now
    comes only from the evidence scout's tags."""
    # 1. Contributors (Name + Role)
    # Use enriched contributors if available, otherwise fallback to CSV authors
    raw_contributors = row.get("contributors")
    if not isinstance(raw_contributors, list):
        # Fallback: Extract from Author_X columns
        author_cols = [c for c in row if c.startswith("Author_")]
        raw_contributors = []
        for col in author_cols:
            name = row[col]
            if name and not pd.isna(name):
                raw_contributors.append({"name": name, "role": "Author"})

    # Drop contributors without a usable name: malformed scout output can yield {"name": None} (or
    # blank/NaN), which violates the authors.name NOT NULL constraint on insert.
    raw_contributors = [
        c for c in raw_contributors if isinstance(c, dict) and isinstance(c.get("name"), str) and c["name"].strip()
    ]

    if not raw_contributors:
        return None

    # 2. Work lookup. Moved above contributor materialization (#96) so the existing-work branch
    # can merge desired contributors instead of relying on WorkContributor objects built before we
    # know whether this is a new or existing work.
    work = _find_work(session, row)

    # Resolve/Create Authors and collect (author, role) pairs to link below. Author creation
    # happens only for entries that will actually be linked to the work (both the new-work and
    # existing-work branches below link every desired pair), so orphan Authors can no longer
    # result from any prod path (two_phase/imports always set skip_enrichment=False); the
    # Dagster ETL's skip_enrichment=True branch can still flush an unlinked Author for an
    # existing work — acceptable for operator-curated re-runs, listed in PR-D's dry-run.
    desired: list[tuple[Author, str]] = []

    seen_contributors: set[tuple[str, str]] = set()
    for c_data in raw_contributors:
        name = c_data["name"].strip()
        # A whitespace-only role is truthy and a non-string role would persist as-is; both
        # must fall back to "Author" (PR #30 review). Valid roles keep their stripped value.
        role = c_data.get("role")
        role = role.strip() if isinstance(role, str) and role.strip() else "Author"
        key = (norm_name(name), role)
        if key in seen_contributors:  # guard: never write the same author+role twice
            continue
        seen_contributors.add(key)
        # A casing variant ("casualfarmer" vs "Casualfarmer") reuses the existing row, and so
        # does a spacing or punctuation variant when exactly one row answers to it (GH #285),
        # instead of creating a duplicate Author (complements the dedup backfill).
        author = find_person(session, Author, name)
        if not author:
            # GH #95: uq_authors_name_lower fires on lower(name), which an exact filter_by
            # would miss for a case-variant race winner — insert_or_requery's recovery path
            # reuses this same case-insensitive lookup instead.
            author, _created = insert_or_requery(
                session,
                Author(name=name),
                lambda name=name: find_person(session, Author, name),
            )

        # Two spellings in one row can name one stored author ("C.G. Drews" and "CG Drews"
        # from two sources): one link, or the work's contributor key is violated.
        if (author, role) not in desired:
            desired.append((author, role))

    # Coerce every enrichment/CSV field that pandas may deliver as NaN before it reaches the ORM.
    # Scalars -> None (SQL NULL); list-typed fields -> [] so downstream iteration/set() can't crash
    # on a float NaN. This single pass is the guard against both 'float object is not iterable' and
    # DatatypeMismatch (NaN into an Integer/Date column) across the whole persist path.
    # GH #241: a year past the pre-order horizon is not stored; an ancient one is.
    original_publication_year = plausible_publication_year(
        _nan_to_none(row.get("original_publication_year")),
        source=row.get("source_priority"),
        title=row.get("Title"),
    )
    description = _nan_to_none(row.get("description"))
    genres = clean_genres(_nan_to_list(row.get("genres")))
    moods = clean_moods(_nan_to_list(row.get("moods")))
    enriched_tropes = _nan_to_list(row.get("enriched_tropes"))
    user_rating = _nan_to_none(row.get("user_rating"))
    user_notes = _nan_to_none(row.get("user_notes"))
    isbn_13 = _nan_to_none(row.get("isbn_13"))
    page_count = _nan_to_none(row.get("page_count"))
    audio_minutes = _nan_to_none(row.get("audio_minutes"))
    publication_date = _nan_to_none(row.get("publication_date"))

    created = not work
    if created:
        work = Work(
            title=stored_form(row["Title"]),
            contributors=[WorkContributor(author=a, role=r) for a, r in desired],
            original_publication_year=original_publication_year,
            description=description,
            genres=genres,
            moods=moods,
        )
        session.add(work)
        session.flush()
    elif not row.get("skip_enrichment"):
        # Update existing work if new metadata found
        work.original_publication_year = original_publication_year or work.original_publication_year
        work.description = description or work.description
        work.genres = genres or work.genres
        work.moods = moods or work.moods
        # GH #96: link newly discovered contributors (deep pass / re-import). Previously the
        # WorkContributor objects dangled off Author.contributions and SQLAlchemy 2.0's removed
        # backref-cascade silently never flushed them (SAWarning) — co-authors were lost and
        # their Author rows orphaned. Mirror the narrator merge below.
        existing_pairs = {(c.author_id, c.role) for c in work.contributors}
        for author, role in desired:
            if (author.id, role) not in existing_pairs:
                work.contributors.append(WorkContributor(author=author, role=role))

    # 3. Edition & Narrators (shared with two_phase.complete_edition — history-format-edit)
    edition = merge_edition_and_narrators(
        session,
        work_id=work.id,
        fmt=row.get("format"),
        isbn_13=isbn_13,
        page_count=page_count,
        audio_minutes=audio_minutes,
        publication_date=publication_date,
        narrator_names=row.get("narrator_names"),
        narrator_source=row.get("narrator_source"),
        apply_metadata=not row.get("skip_enrichment"),
        metadata_sources=row.get("source_priority"),
        work_title=row.get("Title"),
    )

    # 4. Reading History (The actual read event). pd.NaT/NaN are truthy, so guard with pd.isna
    # before calling .date() (which would raise on NaT).
    _raw_date = row.get("date_completed")
    date_completed = pd.to_datetime(_raw_date).date() if _raw_date is not None and not pd.isna(_raw_date) else None

    if date_completed:
        user_id = get_required_user_id()  # per-user: a friend re-reading my book is not a duplicate (ADR-048)
        # GH #95: uq_reading_history_user_edition_date backstops this guard against a
        # concurrent same-read-event race; get_or_create's filters are an exact match for
        # the constraint's columns, so no case-insensitive requery is needed here.
        get_or_create(
            session,
            ReadingHistory,
            edition_id=edition.id,
            date_completed=date_completed,
            user_id=user_id,
            defaults={"user_rating": user_rating, "user_notes": user_notes},
        )

    # 5. Tropes (Only if enriched). enriched_tropes/genres/moods were NaN-coerced to lists above,
    # so the truthy check and set() iteration below are safe even when pandas filled them with NaN.
    if not row.get("skip_enrichment"):
        # Handle Fallback Tags (Moods/Genres)
        all_fallback_tags = set(genres) | set(moods)

        if enriched_tropes:
            for t_data in _valid_tropes(enriched_tropes):
                name = t_data["trope_name"]
                desc = t_data.get("description")
                score = t_data.get("relevance_score", 1.0)
                just = t_data.get("justification")

                standardized_trope = _safe_standardize(
                    trope_manager.standardize_trope, name, description=desc, label=f"trope {name!r}"
                )
                if standardized_trope is None:
                    continue
                existing_link = (
                    session.query(WorkTrope).filter_by(work_id=work.id, trope_id=standardized_trope.id).first()
                )
                if not existing_link:
                    session.add(
                        WorkTrope(work=work, trope=standardized_trope, relevance_score=score, justification=just)
                    )
                else:
                    # Update score/justification if they were missing
                    existing_link.relevance_score = score
                    existing_link.justification = existing_link.justification or just
        else:
            # Fallback genre/mood tropes are a stopgap ONLY for a work with no real (scout) trope, and
            # only when the caller wants them — the two-phase fast pass opts out (write_fallback_tropes
            # =False) because its deep pass supplies the real tropes (Spec #65, 2026-06-23). Cleaned the
            # same way as genres/moods so a fallback can never write a UUID-tailed / unsplit slug.
            # GH #111: "has a real trope" = any linked trope whose cleaned name is NOT a
            # re-encoding of this work's genres/moods (the shared #69 predicate) — the old
            # `justification IS NOT NULL` heuristic misclassified real attractor tropes.
            linked = (
                session.query(Trope.name)
                .join(WorkTrope, WorkTrope.trope_id == Trope.id)
                .filter(WorkTrope.work_id == work.id)
                .all()
            )
            # Every trope status counts (ADR-088): a proposed or rejected scout trope is still the
            # work's own trope, so no fallback is added beside it.
            has_real_trope = any(is_fallback_trope_name(name, work.genres, work.moods) is False for (name,) in linked)
            if row.get("write_fallback_tropes", True) and not has_real_trope:
                fallback_names = {name for tag in all_fallback_tags for name in clean_trope_name(tag)}
                for name in _lock_order(fallback_names):
                    # #70: fallback tags map by EXACT cleaned name only — never
                    # standardize_trope's 0.85 semantic match, which is how mood tags like
                    # "Dark" landed on real tropes ("The Dark Night of the Soul") and
                    # flattened every user's trope fingerprint.
                    standardized_trope = _safe_standardize(
                        trope_manager.get_or_create_fallback_trope, name, label=f"trope {name!r}"
                    )
                    if standardized_trope is None:
                        continue
                    existing_link = (
                        session.query(WorkTrope).filter_by(work_id=work.id, trope_id=standardized_trope.id).first()
                    )
                    if not existing_link:
                        session.add(WorkTrope(work=work, trope=standardized_trope))

    # 6. Series links (GH #300). Last: the savepoint flushes everything above first. Then the title, which
    # may go without its label only once the links that carry it are stored.
    _store_series_links(session, work, row)
    if created:
        _store_bare_title(session, work, row)

    return work
