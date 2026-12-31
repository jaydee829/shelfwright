"""Two-phase enrichment service (Lift 2 Stage 3).

Fast pass: API scouts only (seconds) — persist the Work + log the read immediately.
Deep pass: the slow LLM scouts, run later by the Cloud Tasks internal endpoint, which
re-persists (updates) the SAME Work. Reuses the shared persist_enriched_work so the
catalog is built identically to the ETL and discovery paths (DRY).

Both passes run their scouts (external HTTP/LLM calls) with NO database session held
(GH #94) — a short read session first, then the scouts, then a fresh write session that
re-checks dedup before persisting (the #95 TOCTOU window is back to milliseconds instead
of the scouts' full duration).

This is a parallel surface to mcp/server.py's enrich_and_persist_work (the all-scouts
discovery write tool). enrich_and_persist_work now ROUTES THROUGH enrich_fast (not left
untouched — corrected, final review Minor 6), so it is covered by enrich_fast's
pg_advisory_xact_lock dedup guard the same as every other fast-pass caller: same persist
core, tiered scouts."""

from __future__ import annotations

import logging
import re
import time
import unicodedata
from collections.abc import Callable, Collection, Iterable
from datetime import UTC, datetime
from typing import NamedTuple
from uuid import UUID

from sqlalchemy import Select, func, select
from sqlalchemy import text as sa_text  # aliased: a loop variable in _warm_embeddings shadows 'text' (F402)
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from agentic_librarian.core import search_log
from agentic_librarian.core.formats import require_format
from agentic_librarian.core.llm_json import decode_stray_escapes
from agentic_librarian.core.user_context import current_user_id, get_required_user_id
from agentic_librarian.db.get_or_create import advisory_xact_lock, get_or_create
from agentic_librarian.db.models import (
    Author,
    DetectedDuplicate,
    Edition,
    ReadingHistory,
    Suggestions,
    Work,
    WorkContributor,
)
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.enrichment import alternative_titles, edition_fill, web_fallback
from agentic_librarian.etl.persist import collect_embedding_texts, merge_edition_and_narrators, persist_enriched_work
from agentic_librarian.orchestration.scout_tiers import (
    create_completion_scout_manager,
    create_deep_scout_manager,
    create_fast_scout_manager,
)
from agentic_librarian.scouts.errors import RequiredSourceUnavailableError, SourceUnavailableError
from agentic_librarian.scouts.metadata_scout import ScoutManager
from agentic_librarian.scouts.narrators import name_words
from agentic_librarian.scouts.open_library import OpenLibraryScout
from agentic_librarian.scouts.record_guard import is_derivative
from agentic_librarian.scouts.trope_manager import TropeManager
from agentic_librarian.scouts.utils import EMBED_MODEL, get_cached_embedding
from agentic_librarian.series import compare as series_compare
from agentic_librarian.series import names as series_names
from agentic_librarian.series import service as series_service
from agentic_librarian.style_vocab import settings as style_settings
from agentic_librarian.toread import service as toread

logger = logging.getLogger(__name__)

# Module-level fallback pool for non-API processes; the API lifespan injects its shared
# manager via set_db_manager (GH #102 consolidation — the old "deferred to Stage 4" note was stale).
db_manager = DatabaseManager()


def set_db_manager(new_manager: DatabaseManager) -> None:
    """Override the module db_manager (for tests) — the mcp/server.py pattern."""
    global db_manager
    db_manager = new_manager


def _normalize(s: str) -> str:
    return " ".join((s or "").strip().lower().split())


def _normalized_col(col):
    """SQL-side equivalent of _normalize: lowercase, collapse whitespace, trim."""
    return func.trim(func.regexp_replace(func.lower(col), r"\s+", " ", "g"))


# --- is this book already in the catalog? (GH #285) --------------------------------------------
#
# THE RULE. A catalog work is the book asked for when both hold:
# - TITLE: the two titles fold to the same title (`pitches.title_match.fold_title`: case,
#   spacing, punctuation, Latin accents, "&" for "and" and one leading article do not matter),
#   or one of them, in full, is the other without its trailing Goodreads-style series label
#   (`title_match.without_series_label`): "Fourth Wing" is "Fourth Wing (The Empyrean, #1)".
#   One side always counts in full, so two titles that only share what is in front of their
#   labels are different books. A stored title no longer has the label its series links carry
#   (ADR-129), so there the links stand in for it: "Omnibus (Series, #4-6)" is not the stored
#   "Omnibus" that is linked to Series as 1-3 (`_without_other_volumes`).
#   Or one of them, in full and carrying no such label itself, is the other without its
#   trailing kind-of-book label (`_without_kind_label`): "First Lie Wins" is "First Lie Wins: A
#   Novel". The label is the WHOLE of what follows the title's last colon or spaced dash, and
#   is one of ten (`_KIND_LABELS`: a novel, novel, a memoir, a novella, a thriller, a mystery,
#   a romance, stories, poems, essays). The lookup has this list of its own: the scouts' pattern
#   (`record_guard.strip_labels`) allows free words and edition labels and equated "X" with "X:
#   A Prequel Novella", "X: A Star Wars Story", "X: Special Edition" (PR #306 review). Label
#   against bare only: two titles that both carry a label are compared in full. A match that
#   needs the label dropped is refused when either title is a derivative of the other by the
#   scouts' check (`record_guard.is_derivative`). No other subtitle is dropped.
# - AUTHOR: one of the work's contributors has the same name once case, spacing and
#   punctuation are removed, and accents that are separate marks once decomposed (é, ö, ñ)
#   (`scouts.narrators.name_words`, joined): "James S.A. Corey" is "James S. A. Corey", "CG
#   Drews" is "C.G. Drews", "LeGuin" is "Le Guin".
#
# Before #285 both were compared by `_normalize` (case and whitespace only). The Librarian
# asking with "S.A." for a book stored under "S. A." made a second work, and so did a bare
# title asked for while the catalog held the Goodreads form (an import stores the title cell as
# written; chat asks with the bare title).
#
# HOW IT IS LOOKED UP. Two column-explicit queries, no entity load (CLAUDE.md rule 11): every
# author's (id, name), folded here in Python; then (work id, title, name) for the works of the
# authors whose name matched, where the title rule is applied, again in Python. No title or
# name is compared in SQL, so nothing the rule accepts is narrowed out. The folds are the ones
# the scouts and the Librarian's tools already use; no further spelling rule exists. A title
# asked for WITH a series label that finds a work stored without one costs a few more: whether
# the series links can be read, and those of the works found.
#
# RESIDUALS:
# - Every lookup reads (id, name) of the whole `authors` table (709 rows in prod, 2026-12-23).
#   Narrowing by name in SQL would need the name fold written a second time, in SQL
#   (Postgres has `normalize()` and the `unaccent` extension), and the two kept in step: a
#   difference between them is a row the rule accepts and the query never returns.
# - A subtitle is part of the title: "Mistborn" is not "Mistborn: Secret History". Only the ten
#   kind-of-book labels are dropped, and only exactly: ": A Fable", ": A Prequel Novella" and
#   ": Special Edition" are part of the title (a miss), and so is a label on a title whose
#   other copy carries a series label ("X (S, #1)" / "X: A Novel": neither counts in full).
# - Two different books by one author that share the title in front of a kind label are one
#   work: "X" the novel is "X: Stories", "X: Poems" and "X: A Memoir". The label is dropped
#   against the bare title whatever kind it names.
# - Titles longer than `MAX_TITLE_CHARS` are compared in full only.
# - A series label worded another way ("(Lunar Chronicles Book 3)", no "#") is part of the
#   title, and two titles carrying different labels never match.
# - `fold_title` drops symbols, so titles that differ only by one are one book here: "C++: The
#   Complete Reference" and "C: The Complete Reference", "C# How to Program" and "C How to
#   Program" (same author).
# - A letter that is not a base letter plus a mark stays as it is: "Jo Nesbo" does not find
#   "Jo Nesbø", nor "Stanislaw Lem" "Stanisław Lem". A miss (a second work), not a wrong match.
# - The name fold drops marks in every script. In scripts where a mark is part of
#   the word (Devanagari vowel signs, Japanese voicing marks) two different names can fold
#   alike; they are taken for one author only when the title matches as well.
# - A name with other words is another credit ("Jamie Carrow" / "Jamie S. A. Carrow"; "Carrow,
#   Jamie"). The lookup attaches a request to a work with no review.
# - A book's other titles (UK and US: "Rivers of London" / "Midnight Riot") are different
#   titles here UNLESS THE OWNER ADDED ONE (GH #373, ADR-136, below). Matching them through the
#   sources' "alternative titles" was built for this issue and removed after review (PR #306):
#   those lists also hold the series, boxed sets, excerpts, parts and other volumes, and three
#   rounds of guards each left a way for a request to be attached to another book. No source's
#   list is evidence. Identity by the source's own book id belongs with GH #300.
# - Two different books with one title by one author are one work, as before.
# - This finds an existing WORK. Which author ROW a new book is credited to is persist's
#   decision, by a NARROWER rule than `_author_key` (`persist.same_author_spelling`: the same
#   letters in another spacing or punctuation, no accent removed, initials written together
#   only in capitals), because it shares a row on the name alone: the one existing row that
#   rule gives, or a new row when none or several do (ADR-082 as amended). So a book by "Jo
#   Walton" finds the WORK stored under "J. O. Walton" when the title matches, and a NEW book
#   by "Jo Walton" still gets an author row of its own.
# - Eval baselines taken before #295 and this change differ from runs after them on "already
#   read" behaviour: a read stored under a labelled title is now found.
#
# ALTERNATIVE TITLES (GH #373, ADR-136). A work can carry other titles the owner added through a
# reviewed list (`enrichment/alternative_titles.py`, the rename tool's "also" lines): "Mistborn" is
# also "The Final Empire" and "Mistborn: The Final Empire". Each is compared EXACTLY like the stored
# title, by the rule above and no other: no subtitle is cut from it, and the volume check holds for
# it. A work found by its stored title ranks before one found only by an alternative title. Each
# match made through an alternative title writes one `alternative_title_match` line (the work id and
# the title asked), so that the harm of a wrong one can be counted and found: the books it attached
# are not moved back by any tool. The table is read only once `alternative_titles.readable` says it
# exists; before migration b4c5d6e7f8a9 the lookup asks and answers what it did before.


class _TitleKeys(NamedTuple):
    """What a title is compared on.

    Attributes:
        full: The title in full.
        unlabelled: Without its series label; None when it carries none.
        plain: `full` without its kind-of-book label; None when it carries none.
        plain_unlabelled: `unlabelled` without its kind-of-book label; None when the title
            carries no series label or what is in front of it carries no kind label.
        title: The title as written, whitespace collapsed, for the derivative check.
    """

    full: str
    unlabelled: str | None
    plain: str | None
    plain_unlabelled: str | None
    title: str

    def forms(self) -> set[str]:
        """Every folded form two titles can match on."""
        return {form for form in (self.full, self.unlabelled, self.plain, self.plain_unlabelled) if form is not None}


# What may follow a title's last colon or spaced dash and say only what kind of book it is.
# Exact and whole, case aside: no free words ("A Prequel Novella", "An Inspector Gamache
# Mystery" are other books), no edition labels (PR #306 review).
_KIND_LABELS = frozenset(
    {"a novel", "novel", "a memoir", "a novella", "a thriller", "a mystery", "a romance", "stories", "poems", "essays"}
)
# Looked for in the title's last characters only (the longest label and its separator fit), so
# the cost does not grow with the title.
_KIND_TAIL_CHARS = 16
_KIND_TAIL = re.compile(r"(?:\s?:\s?|\s-\s|\s?[–—]\s?)(?P<kind>[^\W\d_]+(?: [^\W\d_]+)?)$")


def _without_kind_label(title: str) -> str | None:
    """`title` without its trailing kind-of-book label, or None when it carries none or is
    nothing but the label.

    Args:
        title: A title with its whitespace collapsed (`_title_keys` does that).
    """
    tail = title[-_KIND_TAIL_CHARS:]
    found = _KIND_TAIL.search(tail)
    if found is None or found["kind"].casefold() not in _KIND_LABELS:
        return None
    return title[: len(title) - len(tail) + found.start()].strip() or None


def _title_keys(title: str) -> _TitleKeys:
    # Imported here: title_match imports this module.
    from agentic_librarian.pitches.title_match import MAX_TITLE_CHARS, fold_title, without_series_label

    # Whitespace first: every label function below sees single spaces only (PR #306 review:
    # a label pattern on a title with 400 spaces in it ran for seconds under the creation lock).
    written = " ".join(title.split()) if isinstance(title, str) else ""
    # A title with no letter or digit folds to nothing: compared as written, it matches only itself.
    full = fold_title(written) or _normalize(written)
    if len(written) > MAX_TITLE_CHARS:
        # Longer than any real title: no label is looked for, as `without_series_label` does.
        return _TitleKeys(full, None, None, None, written)
    base = without_series_label(written)
    kindless, base_kindless = _without_kind_label(written), _without_kind_label(base.strip()) if base else None
    return _TitleKeys(
        full,
        fold_title(base) if base is not None else None,
        (fold_title(kindless) or None) if kindless else None,
        (fold_title(base_kindless) or None) if base_kindless else None,
        written,
    )


# The parts of the title rule, by name (`title_match`).
SAME_TITLE = "same_title"
WITHOUT_SERIES_LABEL = "without_series_label"
WITHOUT_KIND_LABEL = "without_kind_label"


def _match_kind(a: _TitleKeys, b: _TitleKeys) -> str | None:
    """Which part of the title rule makes `a` and `b` one title, or None. The one decision
    behind both `_same_title` and `title_match`."""
    if a.full == b.full:
        return SAME_TITLE
    if a.full == b.unlabelled or b.full == a.unlabelled:
        return WITHOUT_SERIES_LABEL
    for bare, labelled in ((a, b), (b, a)):
        # Label against bare only: the bare side counts in full and carries no kind label.
        if bare.plain is None and bare.full in (labelled.plain, labelled.plain_unlabelled):
            if is_derivative(a.title, b.title) or is_derivative(b.title, a.title):
                return None
            return WITHOUT_KIND_LABEL
    return None


def _same_title(a: _TitleKeys, b: _TitleKeys) -> bool:
    return _match_kind(a, b) is not None


def _label_in_doubt(labelled: _TitleKeys, bare: _TitleKeys) -> bool:
    """Of two titles that are one to `_same_title`: whether ``labelled`` carries a series label that ``bare`` does not.
    Then only the series links of the work stored as ``bare`` can say whether the label is another volume (ADR-129)."""
    return labelled.unlabelled is not None and bare.unlabelled is None


def another_volume_by_links(a: _TitleKeys, b: _TitleKeys, links_of_a: Iterable, links_of_b: Iterable) -> bool:
    """Whether two titles that are one to `_same_title` are two volumes all the same, by the rule the lookup holds a
    title asked for to (`_without_other_volumes`): one carries a series label, the other none, and the series links of
    the bare one place it elsewhere in a series the label names (`series.display.label_says_another_volume`).

    Args:
        a: One title's keys.
        b: The other's.
        links_of_a: The `series.display.LinkRow` links of the work stored as ``a``; only read when ``a`` is the bare one.
        links_of_b: The same of ``b``.
    """
    # Imported here: it imports title_match, which imports this module.
    from agentic_librarian.series.display import label_says_another_volume

    if _label_in_doubt(a, b):
        return label_says_another_volume(a.title, links_of_b)
    if _label_in_doubt(b, a):
        return label_says_another_volume(b.title, links_of_a)
    return False


class TitleMatch(NamedTuple):
    """How two titles are one title under the rule.

    Attributes:
        kind: The part of the rule that matched: SAME_TITLE (equal in full once folded),
            WITHOUT_SERIES_LABEL (one, in full, is the other without its series label) or
            WITHOUT_KIND_LABEL (one, in full and with no kind label of its own, is the other
            without its kind-of-book label, and without its series label when it has one). A
            part added to the rule later gets a name of its own here.
        whole: The title that counted in full, as written; None for SAME_TITLE.
        dropped: What was dropped from the other title, as written (whitespace collapsed
            for a kind label); None for SAME_TITLE.
    """

    kind: str
    whole: str | None
    dropped: str | None


def title_match(title_a: str, title_b: str) -> TitleMatch | None:
    """How `title_a` and `title_b` are one title under the lookup's rule, or None when they
    are two titles. The same decision as `_same_title`, with the part of the rule named.

    For a caller that acts on a match more heavily than the lookup does. The works-merge tool
    (`etl/dedup_backfill.lookup_rule_pairs`) merges two works on it, and applies only the
    kinds it names itself: a kind added here later is listed for the operator there, not
    merged on the strength of a reason written for another kind (PR #306 review).
    """
    # Imported here: title_match imports this module.
    from agentic_librarian.pitches.title_match import without_series_label

    a, b = _title_keys(title_a), _title_keys(title_b)
    kind = _match_kind(a, b)
    if kind is None:
        return None
    if kind == SAME_TITLE:
        return TitleMatch(SAME_TITLE, None, None)
    if kind == WITHOUT_SERIES_LABEL:
        whole, labelled = (title_a, title_b) if a.full == b.unlabelled else (title_b, title_a)
        kept = without_series_label(labelled) or ""
        return TitleMatch(kind, whole, unicodedata.normalize("NFKC", labelled)[len(kept) :].strip())
    # WITHOUT_KIND_LABEL. The bare side is the one `_match_kind` took: it has no kind label.
    whole, bare, other = (
        (title_a, a, b) if a.plain is None and a.full in (b.plain, b.plain_unlabelled) else (title_b, b, a)
    )
    labelled = front = other.title
    if bare.full != other.plain:
        # Under a series label: the kind label ends what stands in front of that label.
        labelled = unicodedata.normalize("NFKC", labelled).strip()
        front = (without_series_label(labelled) or labelled).strip()
    kept = _without_kind_label(front) or ""
    return TitleMatch(kind, whole, labelled[len(kept) :].strip())


def _author_key(name: str) -> str:
    """What an author's name is compared on; as written when it has no word."""
    return "".join(name_words(name)) or _normalize(name)


def _creation_lock_keys(title: str, author: str) -> list[str]:
    """The keys concurrent creators of one book serialize on (GH #95), sorted: every form the
    title can match on (`_TitleKeys.forms`: in full, without its series label, and each of
    those without a kind-of-book label), each with the author's key.

    Two titles the lookup treats as one book (`_same_title`) always have a key in common,
    given the same author key, so their creators wait for each other and the second one's
    re-check sees the first one's row. Taking the keys in sorted order keeps two creators
    that hold several keys each from deadlocking.

    Residuals: titles that only share a form in front of their labels share a key too (two
    volumes; "X: A Novel" and "X: A Memoir"); they only wait for each other. And a second work
    can still be created by a path that does not come through `enrich_fast`.
    """
    author_key = _author_key(author)
    return sorted(f"{form}|{author_key}" for form in _title_keys(title).forms())


def author_names_select() -> Select:
    """(id, name) of every author: the names are folded in Python (`_author_key`)."""
    return select(Author.id, Author.name)


def works_by_authors_select(author_ids: Collection[UUID], role: str | None = None) -> Select:
    """(work id, work title, contributor name) for every work one of `author_ids` is credited
    on, one row per credit; `matching_works` applies the title rule.

    Args:
        author_ids: The authors whose name matched.
        role: Only credits in this role ("Author"); any role when None.
    """
    statement = (
        select(Work.id, Work.title, Author.name)
        .select_from(WorkContributor)
        .join(Work, Work.id == WorkContributor.work_id)
        .join(Author, Author.id == WorkContributor.author_id)
        .where(WorkContributor.author_id.in_(author_ids))
    )
    return statement if role is None else statement.where(WorkContributor.role == role)


class WorkMatch(NamedTuple):
    """A catalog work that is the book asked for.

    Attributes:
        work_id: The work.
        spelled_as_asked: Its title and one of its credits equal the title and author asked
            for, ignoring case and whitespace only: the match the lookup made before #285.
        by_asked_label: The title asked for carries a series label and the title it was found by does not.
        by_alternative: It was found only by one of its alternative titles (GH #373), not by its stored title.
    """

    work_id: UUID
    spelled_as_asked: bool
    by_asked_label: bool = False
    by_alternative: bool = False


def matching_works(
    rows: Iterable[tuple[UUID, str, str]],
    title: str,
    author: str,
    alternatives: Iterable[tuple[UUID, str, str]] = (),
) -> list[WorkMatch]:
    """The works among `rows` that are the book asked for (the rule above), best first.

    Args:
        rows: (work id, work title, contributor name), as `works_by_authors_select` returns them.
        title: The title asked for.
        author: The author asked for.
        alternatives: (work id, alternative title, contributor name), as
            `alternative_titles.by_authors_select` returns them (GH #373). Compared by the same rule.

    Returns:
        In this order, each ignoring case and whitespace where it says "as asked":
        0. a work found by its stored title, before one found only by an alternative title;
        1. a work whose title and credit are both spelled as asked (the work the lookup
           returned before #285);
        2. a work whose credit is spelled as asked: two different authors can fold to one
           name ("Ali Smith" / "A. Li Smith"), and the one named comes first;
        3. a work whose whole title matches, before one that matches without a series label;
        4. the lowest id.
        The same order for every caller, whatever order the rows arrive in.
    """
    wanted_title, wanted_author = _title_keys(title), _author_key(author)
    asked_title, asked_author = _normalize(title), _normalize(author)
    ranks: dict[UUID, tuple[bool, bool, bool, bool]] = {}
    # Whether the title asked for carries a series label that the title it matched by does not, for
    # the work's best match: a work found in full by its stored title is not put in doubt by a
    # labelled match through one of its alternative titles.
    in_doubt: dict[UUID, tuple[tuple[bool, bool, bool, bool], bool]] = {}
    tagged = [(row, False) for row in rows] + [(row, True) for row in alternatives]
    for (work_id, work_title, name), by_alternative in tagged:
        keys = _title_keys(work_title)
        if _author_key(name) != wanted_author or not _same_title(keys, wanted_title):
            continue
        other_author = _normalize(name) != asked_author
        rank = (
            by_alternative,
            by_alternative or other_author or _normalize(work_title) != asked_title,
            other_author,
            keys.full != wanted_title.full,
        )
        doubt = _label_in_doubt(wanted_title, keys)
        if work_id not in ranks or rank < ranks[work_id] or (rank == ranks[work_id] and not doubt):
            in_doubt[work_id] = (rank, doubt)
        ranks[work_id] = min(rank, ranks.get(work_id, rank))
    ordered = sorted(ranks, key=lambda work_id: (ranks[work_id], str(work_id)))
    return [
        WorkMatch(
            work_id,
            not ranks[work_id][1],
            by_asked_label=in_doubt[work_id][1],
            by_alternative=ranks[work_id][0],
        )
        for work_id in ordered
    ]


def matching_work_ids(rows: Iterable[tuple[UUID, str, str]], title: str, author: str) -> list[UUID]:
    """The ids of `matching_works`, in its order."""
    return [match.work_id for match in matching_works(rows, title, author)]


def matching_work_id(rows: Iterable[tuple[UUID, str, str]], title: str, author: str) -> UUID | None:
    """The best of `matching_works`, or None."""
    return next(iter(matching_work_ids(rows, title, author)), None)


def _without_other_volumes(session: Session, title: str, matches: list[WorkMatch]) -> list[WorkMatch]:
    """`matches` less those that are another volume than the label of `title` says, by their series links
    (`series.display.label_says_another_volume`). A work whose own title carries a label was compared by it."""
    in_doubt = [match.work_id for match in matches if match.by_asked_label]
    if not in_doubt or not series_service.links_can_be_read(session):
        return matches
    # Imported here: it imports title_match, which imports this module.
    from agentic_librarian.series.display import label_says_another_volume, read_links

    links = read_links(session, in_doubt)
    others = {work_id for work_id in in_doubt if label_says_another_volume(title, links[work_id])}
    return [match for match in matches if match.work_id not in others]


def find_work_matches(session: Session, title: str, author: str, *, role: str | None = None) -> list[WorkMatch]:
    """The catalog works that are `title` by `author`, best first; usually one.

    Two queries (see above); one when no author's name matches, none for a blank author. More only
    for a title with a series label that matches a work stored without one (`_without_other_volumes`).

    Args:
        session: An open session.
        title: The title asked for.
        author: The author asked for.
        role: Only a contributor credited in this role counts; any role when None.
    """
    # The one place every catalog lookup passes through (`find_existing_works`/`find_existing_work`:
    # the fast pass, the chat's history and status tools, persist's fallback, the eval readers), so a
    # name a model escaped twice matches what `enrich_fast` stores, decoded (PR #389 review).
    title = decode_stray_escapes(title) if isinstance(title, str) else title
    author = decode_stray_escapes(author) if isinstance(author, str) else author
    if not (author or "").strip():
        return []
    wanted = _author_key(author)
    author_ids = [
        author_id for author_id, name in session.execute(author_names_select()).all() if _author_key(name) == wanted
    ]
    if not author_ids:
        return []
    rows = session.execute(works_by_authors_select(author_ids, role)).all()
    alternatives = (
        session.execute(alternative_titles.by_authors_select(author_ids, role)).all()
        if alternative_titles.readable(session)
        else []
    )
    matches = _without_other_volumes(session, title, matching_works(rows, title, author, alternatives))
    # One line for the match a caller uses, the first: one ranked behind a stored-title match attaches nothing.
    if matches and matches[0].by_alternative:
        search_log.log_alternative_title_match(work_id=matches[0].work_id, title_asked=title)
    return matches


def other_works_titled(session: Session, work_id: UUID, title: str) -> list[UUID]:
    """The other works that `title` would make one book with `work_id` to the lookup: they share a contributor by
    the author rule, in any role, and their stored title, or one of their alternative titles (GH #373), and
    `title` are one title by the title rule. Their series links are not asked: two titles that only the links
    tell apart must not both be stored."""
    credited = session.execute(
        select(Author.name)
        .join(WorkContributor, WorkContributor.author_id == Author.id)
        .where(WorkContributor.work_id == work_id)
    ).scalars()
    wanted, keys = _title_keys(title), {_author_key(name) for name in credited}
    author_ids = [author_id for author_id, name in session.execute(author_names_select()) if _author_key(name) in keys]
    if not author_ids:
        return []
    rows = session.execute(works_by_authors_select(author_ids)).all()
    if alternative_titles.readable(session):
        rows = [*rows, *session.execute(alternative_titles.by_authors_select(author_ids)).all()]
    found = {other for other, other_title, _name in rows if _same_title(_title_keys(other_title), wanted)}
    return sorted(found - {work_id}, key=str)


def find_existing_works(session: Session, title: str, author: str, *, role: str | None = None) -> list[UUID]:
    """The ids of `find_work_matches`, in its order."""
    return [match.work_id for match in find_work_matches(session, title, author, role=role)]


def find_existing_work(session: Session, title: str, author: str) -> UUID | None:
    """The id of the catalog work that is `title` by `author`, or None (`find_existing_works`)."""
    return next(iter(find_existing_works(session, title, author)), None)


def _run_scouts(
    manager, *, title: str, author: str, fmt: str, write_fallback_tropes: bool = True, at_once: bool = False
) -> dict | None:
    """Run a scout tier with NO session held (GH #94 — the external HTTP/LLM calls used
    to pin a pooled connection idle-in-transaction for their whole duration). Returns the
    persist-ready row dict, or None if the scouts found nothing. date_completed=None so
    persist writes NO reading_history (the read-event is logged separately). `at_once`:
    the scouts are asked at the same time (`ScoutManager.collect`, GH #347)."""
    enriched = manager.enrich(title=title, author=author, format=fmt, **({"at_once": True} if at_once else {}))
    if not enriched:
        return None
    return {
        "Title": title,
        "Author_1": author,
        "format": fmt,
        "skip_enrichment": False,
        "date_completed": None,
        **enriched,
        "genres": list(enriched.get("genres") or []),
        "moods": list(enriched.get("moods") or []),
        # after **enriched so a scout payload can never clobber the caller's choice
        "write_fallback_tropes": write_fallback_tropes,
    }


def _persist_row(session, row: dict) -> Work | None:
    """Persist a scouted row via the shared function (the only part needing a session)."""
    return persist_enriched_work(session, row, TropeManager(session=session))


def _request_style_scout(work_id: UUID) -> None:
    """GH #72: after a completed pass, ask for the evidence style scout of the work's
    unscouted subjects (its own Cloud Tasks request; see enrichment/style_scout.py). A
    no-op in `off` mode. Called with NO session open, and it never raises:
    the pass has already committed and must not be failed or retried by this. That includes
    a retired or unknown STYLE_SCOUT_MODE, which the API refuses at startup but a process
    that skipped the check could still hold."""
    try:
        if not style_settings.writes_tags():
            return
        from agentic_librarian.enrichment import style_scout

        style_scout.request(work_id, db_manager=db_manager, user_id=current_user_id.get())
    except Exception:  # noqa: BLE001 - see the docstring
        logger.exception("style scout request failed for work %s", work_id)


def _request_series_order(work_id: UUID) -> None:
    """GH #300: after a new book is stored, queue the order question of each of its series that
    has no answer yet (a task of its own; enrichment/new_series_order.py). Called with NO
    session open, once the series rows are committed, and it never raises: the book is saved.
    Nothing is asked here: this pass runs inside chat turns."""
    try:
        from agentic_librarian.enrichment import new_series_order

        new_series_order.request_for_work(work_id, db_manager=db_manager, user_id=current_user_id.get())
    except Exception:  # noqa: BLE001 - see the docstring
        logger.exception("series order request failed for work %s", work_id)


def _warm_embeddings(row: dict) -> None:
    """GH #123: warm the embedding LRU with every text the persist will standardize, so no
    network embed happens inside the write session (the pool's 5+2 sizing depends on it).
    Best-effort — a warm failure just means that item embeds in-session as before
    (_safe_standardize in etl/persist.py remains the net that degrades gracefully there)."""
    for text in collect_embedding_texts(row):
        try:
            get_cached_embedding(EMBED_MODEL, text)
        except Exception:  # noqa: BLE001 - warming is best-effort; _safe_standardize degrades in-session
            logger.warning("embed warm failed for %r — persist will retry in-session", text)


def _open_library_subjects(work_key: str) -> list[str] | None:
    """The subjects of an Open Library work, or None when Open Library did not answer (or the
    call was not sent: it is paced, and paused after a failure). One request; the caller
    holds no session."""
    try:
        return OpenLibraryScout().work_subjects(work_key)
    except SourceUnavailableError as error:
        logger.info("Open Library subjects not read for %s: %s", work_key, error)
        return None


def _series_links(row: dict) -> list:
    """The series links to store for a scouted row (GH #300, ADR-104; the rule is
    series/compare.py's).

    The title's label is compared with Hardcover's links. Only when they disagree is Open
    Library's opinion read, from what its scout already returned (the work's series link and
    its editions' series text). The work's subjects are the ONE request this can add to a
    lookup. It is made only when the label names a series Hardcover does not list for the
    book ("another series") and no claim of the record is about the label's series or one of
    Hardcover's. It is never made for "another position": a subject names a series and
    cannot settle a position. A request that fails leaves the dispute "not settled"; it is
    never read as "Open Library lists no series".
    """
    title = row.get("Title")
    label = series_names.label_links(title)
    hardcover = series_names.hardcover_links(row.get("series_links"))
    claims = None
    if series_compare.find_disputes(label, hardcover or []):
        record = row.get("open_library_series")
        subjects = None
        work_key = series_compare.subjects_wanted(label, hardcover, record)
        if work_key is not None:
            subjects = _open_library_subjects(work_key)
            if subjects is None:
                record = None
        claims = series_names.open_library_claims(record, subjects)
    plan = series_compare.plan_links(label, hardcover, claims, title=title)
    if plan.rulings:
        logger.info("series of %r: %s", title, "; ".join(series_compare.describe(plan)))
    if plan.withheld:
        left_open = sum(1 for ruling in plan.rulings if ruling.outcome in series_compare.OPEN_OUTCOMES)
        logger.warning(
            "%d series dispute(s) left open for %r: %d of the book's link(s) stored", left_open, title, len(plan.links)
        )
    return list(plan.links)


def _plan_series(row: dict) -> None:
    """Put the series links persist will store on the row, as `work_series` (GH #300).

    Called with NO session open, after the scouts and before the write session, because it
    may ask Open Library (`_series_links`). It never raises: a fault here costs the book its
    series (the backfill's dry run finds it later), never the book."""
    try:
        row["work_series"] = _series_links(row)
    except Exception:  # noqa: BLE001 - see the docstring
        logger.exception("series links could not be planned for %r", row.get("Title"))
        row["work_series"] = []


def enrich_fast(
    title: str,
    author: str,
    fmt: str = "ebook",
    *,
    may_store: Callable[[dict], bool] | None = None,
    sources_at_once: bool = False,
) -> tuple[UUID, bool] | None:
    """Fast pass: de-dup against the catalog; if new, run the API scouts (no session
    held, #94) and persist in a fresh session that RE-CHECKS the dedup (a concurrent
    import may have inserted the work while the scouts ran — the #95 TOCTOU window is
    back to milliseconds). Returns (work_id, created), or None if the scouts found
    nothing. Logs NO reading_history (see add_read_event).

    GH #300: a NEW work's series links are decided between the scouts and the write session
    (`_plan_series`) and stored by persist. A lookup that finds an existing work stores none:
    existing works get theirs from the backfill. Once the new work is committed, the order
    question of its series is queued (`_request_series_order`).

    GH #347: the app's own search for books (`ideas/finds.py`) looks up titles that a model found on
    the web, while a reader waits. Its ``may_store`` is shown what the sources know of a NEW book and
    may refuse it; then nothing is written, no analysis is paid for, and the answer is None. It is
    asked twice, once the sources have answered and again right before the write, since time passes in
    between; both times with no session open. With it, a title that every source missed is not
    searched for on the web (`web_fallback`): that is where it came from, and an invented one would
    cost a second search each time.

    GH #347: ``sources_at_once`` asks the fast sources at the same time instead of one after
    the other (`ScoutManager.collect(at_once=True)`). Only the chat's search asks so, under its
    time limit; the import, adding a book and the web fallback's second pass ask in turn."""
    # GH #81: raises before any session or scout call; nothing is looked up or written.
    fmt = require_format(fmt or "ebook")
    # A model's tool call or answer can hold a letter escaped twice: the author "P. Djèlé
    # Clark" as typed characters was refused by Google Books (eval 2026-12-28).
    title, author = decode_stray_escapes(title), decode_stray_escapes(author)

    with db_manager.get_session() as session:
        existing_id = find_existing_work(session, title, author)
        if existing_id is not None:
            return existing_id, False

    row = _run_scouts(
        create_fast_scout_manager(),
        title=title,
        author=author,
        fmt=fmt,
        write_fallback_tropes=False,
        **({"at_once": True} if sources_at_once else {}),
    )
    search_id, search_outcome = None, None
    if row is None and may_store is not None:
        return None
    if row is None:
        # GH #201: every catalog source missed. The web search may identify the book (and
        # its real spelling), with NO session held while it runs (#94).
        def find_existing_id(found_title: str, found_author: str):
            with db_manager.get_session() as lookup:
                return find_existing_work(lookup, found_title, found_author)

        rescued = web_fallback.rescue(
            title,
            author,
            fmt,
            db_manager=db_manager,
            find_existing=find_existing_id,
            run_scouts=lambda t, a: _run_scouts(
                create_fast_scout_manager(), title=t, author=a, fmt=fmt, write_fallback_tropes=False
            ),
        )
        if rescued is None:
            return None
        if rescued.existing_id is not None:
            return rescued.existing_id, False
        row, title, author = rescued.row, rescued.title, rescued.author
        search_id, search_outcome = rescued.search_id, rescued.outcome

    if may_store is not None and not may_store(row):
        return None
    _warm_embeddings(row)
    _plan_series(row)
    if may_store is not None and not may_store(row):
        return None

    with db_manager.get_session() as session:
        if session.get_bind().dialect.name == "postgresql":
            # GH #95: works can't carry a cross-table unique (title+author spans tables) —
            # serialize concurrent same-book creators instead. xact-scoped: released on commit.
            for key in _creation_lock_keys(title, author):
                session.execute(sa_text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": key})
        existing_id = find_existing_work(session, title, author)  # dedup re-check (#94/#95)
        if existing_id is not None:
            web_fallback.mark(session, search_id, web_fallback.EXISTING, existing_id)
            return existing_id, False
        work = _persist_row(session, row)
        if work is None:
            web_fallback.mark(session, search_id, web_fallback.ERROR)
            return None
        if row.get("metadata_source") == web_fallback.WEB_SEARCH:
            work.metadata_source = web_fallback.WEB_SEARCH
        session.flush()
        web_fallback.mark(session, search_id, search_outcome, work.id)
        work_id = work.id  # a scalar, captured before close (detached-instance rule)
    # Below the `with`: the series rows are committed and no session is open.
    if row.get("work_series"):
        _request_series_order(work_id)
    return work_id, True


def _resolve_active_pick(session, *, work_id: UUID, user_id: UUID) -> bool:
    """GH #130: flip the user's active 'Suggested' pick for work_id to 'Read'. The
    partial unique index (user_id, work_id) WHERE status='Suggested' guarantees at
    most one row; flipping OFF 'Suggested' cannot violate any constraint. Only
    'Suggested' rows are touched — resolved statuses are never rewritten."""
    pick = (
        session.query(Suggestions)
        .filter(
            Suggestions.work_id == work_id,
            Suggestions.user_id == user_id,
            Suggestions.status == "Suggested",
        )
        .first()
    )
    if pick is None:
        return False
    pick.status = "Read"
    return True


# GH #429: the lock class of one reader's reads of one work (`add_read_event`), apart from every other class.
READ_LOCK_NAMESPACE = 429


def add_read_event(
    work_id: UUID,
    *,
    completed,
    rating: int | None,
    notes: str | None,
    fmt: str | None,
    no_format: bool = False,
    fill_format: bool = False,
) -> dict:
    """Log a read-event for the current user against work_id (the existing
    add_book_to_history semantics: a re-read on a new date is a new row; the same
    work+date is a no-op). Requires user context (as_user / the auth dependency).

    GH #130: adding to history resolves any pick active at that moment — any
    'Suggested' row for (user, work_id) is resolved to 'Read' in
    the same transaction, on BOTH branches (a duplicate add still clears a stale
    pick). All four history-writing paths (POST /books, both chat MCP tools, the
    CSV import worker) flow through here and inherit it.

    GH #160/#129: the same holds for the To Read list — the reader's active entry for
    work_id (saved or reading) becomes 'finished' in this transaction, on both branches,
    and the result reports it as `to_read_resolved`. `pick_resolved` keeps its meaning.

    GH #81: a known variant of a format ("e-book") is logged against the canonical
    (work_id, format) edition.

    GH #304: when the work had no edition in that format, the read creates it empty, and
    the format-completion pass is queued for it once this transaction has committed
    (best-effort, `edition_fill.request`). Nothing is queued when the edition already
    existed or the read was already logged.

    GH #429: `no_format=True` (with `fmt` None) is a read stored without a format, asked for
    explicitly; only the Librarian's two tools pass it, inside a chat turn, when no format may be
    written (ADR-142). Every other caller keeps GH #81's guard: `fmt` None is refused. It is
    logged on the work's format-less edition, which
    `uq_editions_work_format` (NULLS NOT DISTINCT) keeps to one per work; nothing is queued
    for it, since there is no format to look up. With `fill_format`, a call in a format for
    a date whose read sits on that format-less edition moves that read to the format's edition
    instead of reporting it as already logged: the reader named the format after the read was
    logged. Only a read whose edition has no format is moved, and only when no read of that
    date is in the format already.

    Returns:
        `read_number`, `already_logged`, `pick_resolved`, `to_read_resolved`, and `title`: the
        work's title as stored (None when the work is gone), so a caller can say which book
        the read is on when it was asked for under another spelling. `format_added` (True) is
        there only when `fill_format` moved a format-less read; `already_logged` is then True.

    Raises:
        UnknownFormatError: `fmt` is not one of the four formats or a known spelling of one
            (None included), unless `no_format` is set.
        ValueError: `no_format` is set and a format was passed too.
        Both are raised before any session is opened: no entry or pick is resolved, nothing
        is written."""
    if no_format:
        if fmt is not None:
            raise ValueError(f"no_format=True with a format ({fmt!r}): a read has a format or it has none")
    else:
        fmt = require_format(fmt)
    user_id = get_required_user_id()
    edition_created = False
    with db_manager.get_session() as session:
        # GH #429: one reader's reads of one work, one at a time (Postgres only; the helper does nothing elsewhere).
        # Without it two calls of one turn (sent in parallel) could both pass the check below and write two rows for
        # one read: on two editions (a format and none) the unique index cannot see it. Taken before the To Read
        # row's lock, and nothing that holds that lock takes this one, so the two cannot deadlock. Released on commit.
        advisory_xact_lock(session, READ_LOCK_NAMESPACE, f"{user_id}:{work_id}")
        # Entry before pick: mark_finished locks the To Read row, and every other writer of
        # both (toread.save / restore clearing a dismissal, the Librarian's
        # update_suggestion_status) takes them in that order. Reversed, two could deadlock
        # (see mark_finished).
        to_read_resolved = toread.mark_finished(session, user_id=user_id, work_id=work_id)
        pick_resolved = _resolve_active_pick(session, work_id=work_id, user_id=user_id)
        prior_reads = (
            session.query(ReadingHistory)
            .join(Edition)
            .filter(Edition.work_id == work_id, ReadingHistory.user_id == user_id)
            .all()
        )
        stored_title = session.execute(select(Work.title).where(Work.id == work_id)).scalar()
        same_day = [r for r in prior_reads if r.date_completed == completed]
        if same_day:
            event = {
                "read_number": len(prior_reads),
                "already_logged": True,
                "pick_resolved": pick_resolved,
                "to_read_resolved": to_read_resolved,
                "title": stored_title,
            }
            format_less = [r for r in same_day if r.edition.format is None] if fill_format and fmt else []
            if format_less and all(r.edition.format != fmt for r in same_day):
                edition, edition_created = get_or_create(session, Edition, work_id=work_id, format=fmt)
                format_less[0].edition = edition
                session.flush()
                event["format_added"] = True
        else:
            # GH #95: uq_editions_work_format backstops this get-then-create against a
            # concurrent add_read_event/persist race for the same (work_id, format).
            edition, edition_created = get_or_create(session, Edition, work_id=work_id, format=fmt)
            session.add(
                ReadingHistory(
                    edition_id=edition.id,
                    user_id=user_id,
                    date_completed=completed,
                    user_rating=rating,
                    user_notes=notes,
                )
            )
            session.flush()
            event = {
                "read_number": len(prior_reads) + 1,
                "already_logged": False,
                "pick_resolved": pick_resolved,
                "to_read_resolved": to_read_resolved,
                "title": stored_title,
            }
    # GH #304. Here, not in the callers, so that every path that logs a read gets it; and
    # below the `with`, so the edition is committed and no session is open (edition_fill, ORDER).
    # A format-less edition has nothing to look up (GH #429).
    if edition_created and fmt is not None:
        edition_fill.request(work_id, fmt, user_id=user_id)
    return event


# GH #304: how the completion pass chooses among a work's Author credits. A work can carry a
# credit that is not an author of the book (prod: "Cinder" is also credited to "Perfection
# Learning Corporation", a publisher). Asked under such a name the catalog sources' records are
# refused as another author's (`record_guard.judge_record`), and the fill stored a model's
# narrator and length with no ISBN and no date.
#
# A work with ONE Author credit is filled as it always was: one pass of every scout. Only a
# work with several has its credit chosen first, and only the catalog sources are asked for
# that; the model scout is asked once, under the credit chosen.
#
# At most this many credits are asked about, in name order.
MAX_AUTHOR_CREDITS_ASKED = 3
# The asking stops at the first credit this many catalog sources stand behind. One is not
# proof: recorded live, Google Books lists a "Cinder" volume whose only author is that
# publisher (test_scout_live_fixtures.py).
CONFIRMING_CATALOG_SOURCES = 2
# A further credit is asked about only while the rounds so far took no longer than this.
# By arithmetic from the code's timeouts, not measured:
# - one round of the catalog sources: Hardcover two requests (search, book) of 4 tries x 10 s
#   plus 6 s of backoff (0 + 2 + 4), 92 s; Google Books one such request, 46 s; Open Library
#   two requests of about 15 s, 30 s. About 170 s.
# - so the choosing ends within this + about 170 s (about 230 s); the chosen credit's answers
#   are kept and not asked for again;
# - the merge's ISBN lookups, as in every pass: up to about 28 s (ADR-083).
# About 260 s against the request's 300 s (Cloud Run). NOT counted: Hardcover's thinner-query
# retries when it refuses a query (up to two more book requests, four for an audiobook; a
# refusal is normally answered at once), and an audiobook's model call (120 s a try, up to
# five tries), which could outrun the request on its own before this change and still can.
# A request that is cut off is redelivered; the endpoint gives a task up after its sixth run
# (api/internal.py).
EXTRA_CREDIT_BUDGET_SECONDS = 60

# GH #304 (the sweep of 2026-12-25): the source a fill cannot do without, by `source_name`.
# Hardcover is the first choice for every field the pass stores, and what the other sources
# give in its place is second-best: when the ten fills that sweep completed without it were
# run again, eight changed (dates filled, page counts corrected, two ISBNs replaced). A
# second-best fill is also permanent: an edition with any detail leaves the operator sweep's
# `empty` class. So when Hardcover did not answer, the pass stores NOTHING and answers
# `SOURCE_UNAVAILABLE`; the endpoint answers 503 and the queue delivers the task again
# (api/internal.py).
#
# "Did not answer" is every case `HardcoverScout._graphql` raises for, not the 429 alone: a
# 429 or 5xx that outlasted the HTTP retries, a timeout, a refused connection, a 401. The
# pass cannot tell a short outage from a long one, and the two mistakes are not equal.
# Waiting costs six short runs and leaves an `empty` edition that the sweep plans again;
# not waiting is the permanent second-best fill above (three days of them while the key was
# expired, 2026-12-20 to 23, and nothing said so). The price: during an outage that outlasts
# the redeliveries (about five minutes) a reader-chosen edition gets no details at all,
# where it used to get the other sources', until an operator runs the sweep. The same holds
# for ONE book whose requests Hardcover keeps failing while it answers for every other: it
# cannot be told from an outage, is given up on every sweep, and stays empty.
#
# NOT an outage, and filled from the other sources as before: Hardcover answering that it
# has no such book; answering with GraphQL `errors` (a refused query is asked again thinner,
# then read as no record); a scout that raised anything else (it broke on an answer it got,
# and would break on the next one); no HARDCOVER_API_KEY at all (the scout asks nothing).
#
# Nothing paid runs first. Hardcover is the first scout asked (priority 1 of
# `create_completion_scout_manager`; test_scout_factories.py pins the order) and
# `ScoutManager.collect` ends the asking at it: on such a delivery Google Books, Open
# Library and an audiobook's model call are not made.
#
# Time, by arithmetic from the code's timeouts, not measured. One Hardcover request is sent
# at most 4 times (the session's `Retry`: total=3, waits of 0 + 2 + 4 s, Retry-After not
# honoured; test_scout_manager_parts.py). Rate-limited, the answers come at once: about 6 s
# to the 503. Timing out: 4 tries x 10 s + 6 s, about 46 s; up to about 92 s when the
# search answered only on its last try and the book request then got no answer; and for a
# work with several Author credits up to about 150 s, the rounds before the failing one
# included (EXTRA_CREDIT_BUDGET_SECONDS). The delivery ends at the first request that gets
# no answer, so it is never longer than the same delivery was before this rule, which fits
# the request's 300 s by the arithmetic above.
EDITION_FILL_MUST_ANSWER = ("HardcoverScout",)
# What `complete_edition` answers then.
SOURCE_UNAVAILABLE = "source_unavailable"


def _clock() -> float:
    """Seconds on a clock that only moves forward (a seam for tests)."""
    return time.monotonic()


def _author_credits(work: Work) -> list[str]:
    """The work's Author credits, each name once, in name order. `work.contributors` has no
    order of its own: the first one was whichever the database returned first."""
    names = {c.author.name for c in work.contributors if c.role == "Author"}
    return sorted(names, key=lambda name: (name.casefold(), name))


class _CreditAnswer(NamedTuple):
    """What the catalog sources answered when asked under one Author credit.

    Attributes:
        author: The credit asked under.
        found: The catalog sources' answers (`ScoutManager.collect`).
        support: The sources that stand behind the credit (`ScoutManager.supporting`).
    """

    author: str
    found: list
    support: list[tuple[int, str]]


def _choose_author_credit(
    manager: ScoutManager, work_id: UUID, title: str, authors: list[str], fmt: str
) -> _CreditAnswer | None:
    """Choose the Author credit a several-credit work is filled under. Asks the CATALOG
    sources only, under each credit in name order, at most `MAX_AUTHOR_CREDITS_ASKED`.

    The asking stops at the first credit `CONFIRMING_CATALOG_SOURCES` catalog sources stand
    behind. Otherwise the credit more of them stand behind is chosen; between equals the one
    a higher-priority source stands behind (Hardcover first: the manager's own order); then
    the earlier name, which is logged as a tie. A source stands behind a credit only with a
    record of the book that lists that name (`ScoutManager.supporting`).

    Credits not asked about. A further credit is asked about only while the rounds so far
    took no longer than `EXTRA_CREDIT_BUDGET_SECONDS`, and credits past the limit are never
    asked about. When the asking ends unconfirmed with such a credit left, the best credit
    so far is chosen if a catalog source stands behind it. If none stands behind any credit
    asked, None: a credit not asked about could be the real author, and going on would ask
    the model under a name no catalog knows and store its narrator and length alone.

    Residuals: a wrong credit two catalog sources stand behind ends the asking. A wrong
    credit a single source stands behind is chosen when no source knows the book under its
    author, and wins a tie when its name is the earlier one. Each credit asked is one more
    round of the catalog sources.

    Returns:
        The chosen credit with the catalog answers it got; None when a credit was left
        unasked and no catalog source stood behind any credit asked.

    Raises:
        RequiredSourceUnavailableError: Hardcover did not answer in one of the rounds
            (`EDITION_FILL_MUST_ANSWER`). What earlier rounds found is dropped with it.
    """
    credits = authors[:MAX_AUTHOR_CREDITS_ASKED]
    asked: list[_CreditAnswer] = []
    out_of_time: list[str] = []
    confirmed = False
    started = _clock()
    for index, author in enumerate(credits):
        if index and _clock() - started > EXTRA_CREDIT_BUDGET_SECONDS:
            out_of_time = credits[index:]
            break
        # edition_only: see `_scout_edition`. bounce=False: a Hardcover record another source
        # contradicts is left out, not looked up again (GH #230), so a fill's Hardcover
        # requests stay what the edition sweep paces to (edition_fill_sweep).
        found = manager.collect(
            title, author, fmt, catalog=True, edition_only=True, must_answer=EDITION_FILL_MUST_ANSWER, bounce=False
        )
        answer = _CreditAnswer(author, found, manager.supporting(found, title=title, author=author))
        asked.append(answer)
        if len(answer.support) >= CONFIRMING_CATALOG_SOURCES:
            confirmed = True
            break

    def backing(answer: _CreditAnswer) -> tuple[int, list[int]]:
        return -len(answer.support), [place for place, _name in answer.support]

    def names(answer: _CreditAnswer) -> str:
        return ", ".join(name for _place, name in answer.support) or "none"

    # min() keeps the first of equals: name order.
    best = min(asked, key=backing)
    past_the_limit = authors[MAX_AUTHOR_CREDITS_ASKED:]
    not_asked = [] if confirmed else [*out_of_time, *past_the_limit]

    # WARNING, not INFO: the app configures no logging. Catalog data only.
    if not_asked:
        reasons = []
        if out_of_time:
            reasons.append(f"the first {len(asked)} took {_clock() - started:.0f} s")
        if past_the_limit:
            reasons.append(f"at most {MAX_AUTHOR_CREDITS_ASKED} credits are asked about")
        logger.warning(
            "edition fill of work %s (%s): no Author credit was confirmed by %d catalog sources; not asked: %s (%s); "
            "%s (GH #304)",
            work_id,
            fmt,
            CONFIRMING_CATALOG_SOURCES,
            ", ".join(repr(name) for name in not_asked),
            "; ".join(reasons),
            f"going on under {best.author!r} (catalog sources: {names(best)})"
            if best.support
            else "no catalog source stood behind a credit asked, so nothing is stored",
        )
        if not best.support:
            return None
    tied = [
        answer.author for answer in asked if answer is not best and answer.support and backing(answer) == backing(best)
    ]
    if tied:
        # Name order decided, and the earlier name may be the wrong one.
        logger.warning(
            "edition fill of work %s (%s): a tie between Author credits %r and %s, each backed by %s; "
            "filled under %r, the earlier name (GH #304)",
            work_id,
            fmt,
            best.author,
            ", ".join(repr(name) for name in tied),
            names(best),
            best.author,
        )
    unknown = [answer.author for answer in asked if not answer.support and answer is not best]
    if best.support and unknown:
        # A credit the catalogs do not know under this book is something an operator should
        # be able to find.
        logger.warning(
            "edition fill of work %s (%s): filled under Author credit %r (catalog sources: %s); "
            "no catalog source stands behind: %s (GH #304)",
            work_id,
            fmt,
            best.author,
            names(best),
            ", ".join(repr(name) for name in unknown),
        )
    return best


def _scout_edition(work_id: UUID, title: str, authors: list[str], fmt: str) -> dict:
    """The completion scouts' answer for the edition. Called with NO session open (GH #94).

    One Author credit: one pass of every scout under it, as before GH #304. Several: the
    credit is chosen with the catalog sources alone (`_choose_author_credit`), then the other
    scouts (for an audiobook, the model) are asked ONCE under it, and the chosen credit's
    catalog answers, kept from the choosing, are merged with theirs. Answers under different
    credits are never mixed, and a fill makes the model calls it made before.

    Every scout is asked with `edition_only`: the pass fills ONE existing edition, so a
    source gives a page count only from an edition in the medium of this format, never the
    book's own count or another medium's.

    Returns:
        The merged row (`ScoutManager.enrich`); {} when no scout found anything, or when the
        choosing left a credit unasked (out of time, or past the limit) with no catalog
        source behind any credit asked. The pass
        then answers "empty" and stores nothing. Nothing queues the fill again by itself: a
        reader-chosen edition that is still `empty` is planned the next time an operator
        runs the sweep (etl/edition_fill_sweep.py).

    Raises:
        RequiredSourceUnavailableError: Hardcover did not answer (`EDITION_FILL_MUST_ANSWER`).
            No scout after it was asked: not the model either.
    """
    manager = create_completion_scout_manager()
    if len(authors) == 1:
        return manager.enrich(
            title=title,
            author=authors[0],
            format=fmt,
            edition_only=True,
            must_answer=EDITION_FILL_MUST_ANSWER,
            bounce=False,  # see `_choose_author_credit`
        )
    chosen = _choose_author_credit(manager, work_id, title, authors, fmt)
    if chosen is None:
        return {}
    others = manager.collect(title, chosen.author, fmt, catalog=False, edition_only=True)
    return manager.merge([*chosen.found, *others], title=title, author=chosen.author, format=fmt)


def complete_edition(work_id: UUID, fmt: str) -> str:
    """Format-completion pass (history-format-edit spec): fill the (work_id, fmt)
    edition's metadata. Queued after a history-entry format change, and since GH #304 for
    an edition a Start reading or a logged read created (enrichment/edition_fill.py). Fast
    API scouts always (ISBN, pages/audio minutes, and a publication date when the edition
    has none: a stored date is never replaced); audiobook scouts only when fmt is an
    audiobook. Deliberately NEVER LLMTropeScout — the Work is unchanged; this pass must not
    touch deep_enriched_at or the deep pass's retry gating. Style is not scouted here: for
    an audiobook the evidence style scout is requested once the pass is done (GH #72).

    GH #304: a work with several Author credits is filled under the one the catalog sources
    stand behind (`_scout_edition`): the first credit the database returned could be one no
    catalog knows. And a page count is stored only when it is an edition's in the medium of
    this format (print, ebook or audio: a paperback fill can store a hardcover's count;
    `edition_only`): the book's own count describes some other edition, and any stored
    detail takes the edition out of the operator sweep's `empty` class for good
    (etl/edition_fill_sweep.py).

    Same session discipline as the other passes here (#94): short read session, scouts
    with NO session held, fresh write session. Idempotent (all merges) — Cloud Tasks
    redelivery is safe.

    Returns:
      "missing" — work, its Author link, or the (work_id, fmt) edition is not there (also
                  when the work or edition vanished while scouts ran — re-checked in the
                  write session). Nothing a retry would change; the endpoint answers 404,
                  which Cloud Tasks redelivers all the same (see api/internal.py).
      "source_unavailable" — Hardcover did not answer: rate-limited, timed out, refused, or
                  its key was refused (`EDITION_FILL_MUST_ANSWER`, GH #304). NOTHING is
                  stored, no other source and no model was asked, and no style scout is
                  requested. The endpoint answers 503 so the queue delivers the task again,
                  and gives it up on its sixth run (api/internal.py); the edition is then
                  as it was, and still `empty` for the operator sweep if it was.
      "empty"   — no scout contributed anything, INCLUDING the case where Hardcover answered
                  that it has no such book and every OTHER scout failed: a transient outage
                  of those lands here, because ScoutManager.enrich
                  swallows each scout's exception internally and returns {} when nobody
                  contributed (the GH #98 guard). This is a deliberate FINAL state, not a
                  transient error to retry-loop: what the reader did is already saved. The
                  pass is queued for this edition again only by a history format edit ONTO
                  it (which checks the edition's details); a later read or Start reading in
                  the format finds the edition and queues nothing, and the only sweep of
                  editions is the operator's (etl/edition_fill_sweep.py;
                  enrichment/edition_fill.py lists how a fill is lost). Unlike the
                  deep pass there is no requeue-sweep backstop economics to protect. A 500 → Cloud Tasks retry only
                  occurs for failures OUTSIDE the scout manager (persist/DB errors), which
                  propagate uncaught. Also (GH #304) a work with several Author credits
                  whose choosing left a credit unasked (out of time, or more than three
                  credits) with no catalog source behind any credit asked
                  (`_choose_author_credit`): nothing is stored, so the edition stays as it
                  was.
      "done"    — scouted values merged onto the edition."""
    fmt = (fmt or "")[:50]

    with db_manager.get_session() as session:
        work = session.get(Work, work_id)
        if work is None:
            return "missing"
        authors = _author_credits(work)
        if not authors:
            return "missing"
        title = work.title  # scalars captured before close (detached-instance rule)
        edition = session.query(Edition).filter_by(work_id=work_id, format=fmt).first()
        if edition is None:
            return "missing"

    try:
        enriched = _scout_edition(work_id, title, authors, fmt)
    except RequiredSourceUnavailableError as outage:
        # WARNING, not INFO: the app configures no logging. Catalog data only.
        logger.warning(
            "edition fill of work %s (%s): %s did not answer; nothing is stored and the task is to be "
            "delivered again (GH #304)",
            work_id,
            fmt,
            outage.source_name,
        )
        return SOURCE_UNAVAILABLE
    if not enriched:
        return "empty"

    narrator_names = [n for n in (enriched.get("narrator_names") or []) if isinstance(n, str) and n.strip()]

    with db_manager.get_session() as session:
        if session.get(Work, work_id) is None:
            # Deleted while the scouts ran with no session held — same honesty rule as
            # enrich_deep's empty path.
            return "missing"
        if session.query(Edition).filter_by(work_id=work_id, format=fmt).first() is None:
            # The (work_id, fmt) edition was deleted mid-pass (operator cleanup tooling deletes
            # editions for real) — re-check it in the WRITE session too, else
            # merge_edition_and_narrators would silently RECREATE it. Same honesty rule as the
            # Work re-check above and enrich_deep's deleted-mid-pass cases.
            return "missing"
        merge_edition_and_narrators(
            session,
            work_id=work_id,
            fmt=fmt,
            isbn_13=enriched.get("isbn_13"),
            page_count=enriched.get("page_count"),
            audio_minutes=enriched.get("audio_minutes"),
            publication_date=enriched.get("publication_date"),
            narrator_names=narrator_names,
            narrator_source=enriched.get("narrator_source"),
            # The edition always exists here (checked above), and the merge dates an existing
            # edition only when asked: without this the fetched date was dropped (GH #304).
            fill_missing_publication_date=True,
            metadata_sources=enriched.get("source_priority"),
            work_title=title,
        )
        session.flush()
    if "audiobook" in fmt.lower():
        # A new audiobook edition and its narrators; a no-op in `off` mode.
        _request_style_scout(work_id)
    return "done"


def enrich_deep(work_id: UUID) -> str:
    """Deep pass (Cloud Tasks target). The pass itself is `_enrich_deep_pass`, whose
    docstring lists the return values. GH #72: when the pass returns "done" or "redirected",
    and STYLE_SCOUT_MODE is `tags`, the evidence style scout is requested for the
    work, after every session of the pass has closed. On a redirect the work scouted is the
    twin the data landed on, not the duplicate that was invoked. "empty" requests nothing
    (see `_enrich_deep_pass`)."""
    completed: list[UUID] = []
    result = _enrich_deep_pass(work_id, completed)
    if completed:
        _request_style_scout(completed[0])
    return result


def _enrich_deep_pass(work_id: UUID, completed: list[UUID]) -> str:
    """The deep pass. `completed` receives the id of the work to request the style scout for
    (see `enrich_deep`); it stays empty when the pass returns "missing" or "empty".

    The pass: read the Work's identity in a short session, run
    the slow LLM scouts with NO session held (#94 — previously minutes idle-in-transaction
    at enrich-queue concurrency 4, where a late transient failure also re-paid every LLM
    call), then re-persist in a fresh session.

    GH #141: the write session's persist_enriched_work re-checks dedup by SCOUT-CANONICAL
    identity (title + author as the scouts now report them), which can differ from the
    invoked work's own (possibly dirty) identity and resolve to a DIFFERENT existing Work
    — the invoked row's twin. This is not undone (the persist legitimately lands on the
    twin — it's the same book); refusing would require re-plumbing persist_enriched_work's
    many callers for zero data benefit. Instead the redirect is recorded in
    detected_duplicates (the works-merge tool's feed) and the INVOKED row is stamped, so
    the requeue sweep stops re-listing it (closing the paid-pass-burning loop).

    Returns one of:
      "missing"    — no Work has that id, or it has no linked Author (non-retryable). Also
                     returned (final-review Minor 7 honesty fix) if the write session's
                     persist_enriched_work returns None — nothing was persisted and
                     deep_enriched_at was never stamped, so "done" would be a lie; "missing"
                     tells the caller (api/internal.py) this is non-retryable the same way an
                     already-gone Work is, rather than falsely reporting success. Also
                     returned (PR #126 review) if the empty-path stamp session finds the Work
                     gone — it was deleted while the slow scouts were running with no session
                     held. Also returned (#141) if the redirect path's re-load of the invoked
                     row by id finds it gone — same deleted-mid-pass honesty rule.
      "empty"      — the scouts yielded nothing to add this pass, and the Work still exists. A
                     SHORT session stamps work.deep_enriched_at = now() anyway (GH #97): the
                     timestamp means "the deep pass COMPLETED", including confirmed-empty — the
                     caller (api/internal.py) decides retryability from the work's real-trope
                     state, not from this string alone. An exception raised before this point
                     propagates uncaught, leaving deep_enriched_at unstamped so Cloud Tasks
                     retries the whole pass.
      "done"       — the scouts found something AND the write session actually persisted +
                     stamped deep_enriched_at on the SAME Work in the SAME session.
      "redirected" — (#141) the scouts found something, but persist landed it on a DIFFERENT
                     existing Work (the twin) instead of the invoked one. The invoked row is
                     stamped deep_enriched_at (the pass DID complete) and a detected_duplicates
                     row is recorded; the twin's data is untouched by this function beyond
                     persist's own write. Non-retryable success — see api/internal.py.

    Reviewer-found bug (fixed here): the redirect branch used to INSERT the detected_duplicates
    row (work_id_a=work_id) BEFORE re-loading the invoked work by id. If the invoked row had
    been deleted mid-pass, that insert FK-violated on work_id_a, and the raised exception rolled
    back the WHOLE write session — including the twin's already-`persist`ed pass data in the
    same transaction — even though the function documents a clean "missing" return for exactly
    this case. The existence check now runs FIRST, before any write, so a vanished invoked row
    takes the "missing" path without touching the twin's legitimately-persisted data. Residual:
    there is still a TOCTOU window between this get() and the session's eventual commit — the
    invoked row could be deleted in that gap and the FK violation is possible in principle, but
    it is now a millisecond window instead of spanning the full scout call, matching the same
    residual accepted elsewhere in this module (#94/#95)."""
    with db_manager.get_session() as session:
        work = session.get(Work, work_id)
        if work is None:
            return "missing"
        # Known residual (GH #304): the first Author credit the database returns, which on a
        # work with a wrong extra credit can be that one. The completion pass chooses by what
        # the catalog sources stand behind (`_choose_author_credit`); this pass asks models
        # only, so it has no such evidence, and its prompts then name the wrong author.
        author = next((c.author.name for c in work.contributors if c.role == "Author"), None)
        if author is None:
            return "missing"
        title = work.title  # scalars captured before close (detached-instance rule)
        # GH #429: never the format-less edition a read with no format sits on: the scouts need a format, and
        # persist would write what they find into that edition.
        fmt = next((e.format for e in work.editions if e.format is not None), "ebook")

    row = _run_scouts(create_deep_scout_manager(), title=title, author=author, fmt=fmt)
    if row is None:
        # scouts found nothing to add; the pass is done (not retryable on its own), but
        # stamp completion so the requeue sweep doesn't treat this work as never-attempted.
        with db_manager.get_session() as session:
            w = session.get(Work, work_id)
            if w is None:
                # The Work was deleted while the slow scouts were running. Falling through
                # to "empty" would make the internal endpoint 503 and buy a pointless Cloud
                # Tasks retry before the next pass 404s anyway -- report "missing" now, same
                # honesty rule as the other non-retryable cases in this function.
                return "missing"
            w.deep_enriched_at = datetime.now(UTC)
        # Not marked completed: an empty pass on a work with no real trope is answered 503
        # and redelivered up to GIVE_UP_AFTER_RETRIES times (api/internal.py). Requesting
        # the style scout from each would queue overlapping style tasks for one work; the
        # re-scout tool's "never scouted" selection picks such a work up instead.
        return "empty"

    _warm_embeddings(row)

    with db_manager.get_session() as session:
        persisted = _persist_row(session, row)
        if persisted is None:
            # Nothing was persisted (e.g. the scouted row had no usable contributor to attach
            # to — persist_enriched_work's own "no work" case) and deep_enriched_at was never
            # stamped. Reporting "done" here would be dishonest: the caller would treat a
            # no-op as success. "missing" makes it non-retryable the same way an already-gone
            # Work is (final-review Minor 7).
            return "missing"
        if persisted.id == work_id:
            persisted.deep_enriched_at = datetime.now(UTC)
            session.flush()
            completed.append(work_id)
            return "done"

        # #141: persist's dedup re-check resolved a DIFFERENT existing work (the twin) — same
        # book, dirty invoked-row identity. Do NOT undo the twin's write. Record the redirect
        # (upsert-or-ignore: a redelivered Cloud Tasks retry must not pile up duplicate rows)
        # and stamp the INVOKED row, re-loaded by id since `persisted` is the twin, not it.
        #
        # Existence check FIRST, before the detected_duplicates insert (reviewer finding): the
        # invoked row may have been deleted while the slow scouts ran with no session held. If
        # it's gone, work_id_a=work_id would FK-violate on insert and roll back this whole write
        # session — including the twin's persist above, in the SAME transaction — turning the
        # documented "missing" return into unreachable dead code and destroying the twin's
        # legitimate data as collateral damage. Checking first keeps the vanished-row case a
        # clean no-op read. A millisecond TOCTOU window remains between this get() and commit
        # (same residual accepted elsewhere in this module, #94/#95).
        invoked = session.get(Work, work_id)
        if invoked is None:
            # The invoked row was deleted while the slow scouts were running (same
            # deleted-mid-pass honesty rule as the other "missing" cases above).
            return "missing"
        session.execute(
            pg_insert(DetectedDuplicate)
            .values(work_id_a=work_id, work_id_b=persisted.id, source="deep_pass_redirect")
            .on_conflict_do_nothing(index_elements=["work_id_a", "work_id_b"])
        )
        invoked.deep_enriched_at = datetime.now(UTC)
        session.flush()
        completed.append(persisted.id)
        return "redirected"
