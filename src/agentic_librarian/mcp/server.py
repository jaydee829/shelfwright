from __future__ import annotations

import inspect
import logging
import math
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime
from uuid import UUID

import numpy as np
from pydantic import BaseModel, Field
from sqlalchemy import ColumnElement, Select, case, func, or_, select
from sqlalchemy.orm import aliased, joinedload, selectinload

from agentic_librarian.api.tropes import ranked_tropes
from agentic_librarian.availability import service as availability_service
from agentic_librarian.availability.links import build_links
from agentic_librarian.chat import transcript
from agentic_librarian.core import turn_context
from agentic_librarian.core.formats import FORMAT_CHOICES, canonical_format
from agentic_librarian.core.user_context import get_required_user_id
from agentic_librarian.db.get_or_create import advisory_xact_lock, get_or_create
from agentic_librarian.db.models import (
    TROPE_APPROVED,
    Conversation,
    Edition,
    Message,
    ReadingHistory,
    Series,
    Suggestions,
    ToRead,
    Trope,
    UserLibrary,
    Work,
    WorkContributor,
    WorkSeries,
    WorkTrope,
)
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.enrichment import edition_fill, two_phase
from agentic_librarian.enrichment.tasks import enqueue_enrichment
from agentic_librarian.etl.genre_match import AskedGenre, asked_genres
from agentic_librarian.etl.trope_predicate import is_fallback_trope_name
from agentic_librarian.pitches import service as pitches
from agentic_librarian.pitches.format_match import mentions_format
from agentic_librarian.pitches.title_match import (
    DIRECT,
    NO_MATCH,
    fold_title,
    is_title_of,
    match_strength,
    names_title,
)
from agentic_librarian.pitches.volume_match import SeriesVolume, names_volume
from agentic_librarian.reader_profile import ranking as reader_profile_ranking
from agentic_librarian.reader_profile import reads as reader_profile_reads
from agentic_librarian.scouts.trope_manager import TropeManager
from agentic_librarian.scouts.utils import EMBED_MODEL, get_cached_embedding
from agentic_librarian.series import place as series_place
from agentic_librarian.series.stored_title import series_names
from agentic_librarian.style_vocab import reads as style_reads
from agentic_librarian.style_vocab import tag_embeddings
from agentic_librarian.toread import format_asks
from agentic_librarian.toread import service as toread
from mcp.server.mcpserver import MCPServer

logger = logging.getLogger(__name__)

# Initialize MCP server
mcp = MCPServer("agentic_librarian")

# Initialize DatabaseManager (ADR-006)
db_manager = DatabaseManager()


def set_db_manager(new_manager: DatabaseManager):
    """Override the global db_manager (primarily for testing)."""
    global db_manager
    db_manager = new_manager


def _parse_uuid(value) -> UUID | None:
    """Validate an agent-supplied id as a UUID; None on anything else (SEC-002).
    Agents may pass titles or garbage where ids belong (REC-016) — never let that
    reach a psycopg2 UUID cast."""
    if not value:
        return None
    if isinstance(value, UUID):
        return value
    try:
        return UUID(str(value).strip())
    except (ValueError, TypeError):
        return None


def _current_user_id_or_none() -> str | None:
    """Best-effort attribution for the deep-enrichment enqueue (#100): chat tools run inside
    the turn's as_user(...) scope (chat/turn.py sets it around the driver; make_async_tool's
    asyncio.to_thread copies contextvars), so the user is normally present here — but the
    enqueue itself is best-effort by design, so a missing ambient user must never crash it."""
    try:
        return str(get_required_user_id())
    except Exception:  # noqa: BLE001 - defensive: no ambient user is a valid state for this call
        return None


def _normalize_status(value, allowed: tuple[str, ...]) -> str | None:
    """Case-insensitively match an agent-supplied status to a canonical member of
    `allowed`; None if it matches nothing (SEC-002: strict enum, no coercion)."""
    if not isinstance(value, str):
        return None
    needle = value.strip().lower()
    for canonical in allowed:
        if canonical.lower() == needle:
            return canonical
    return None


def _found_by_title(given) -> UUID | None:
    """The id of the one book found in this turn whose title `given` is, alone or with its author.

    None when no such book or more than one was found, and outside a turn. The rest of the catalog
    is not looked at: the caller may mean a book from the web that has the same title. For the same
    reason a title looked up without getting an id counts as one more book, unless it was the found
    book that was looked up.
    """
    named = [book for book in turn_context.found_books() or () if is_title_of(given, book.title, book.authors)]
    found = [book for book in named if book.work_id]
    for sought in (book for book in named if not book.work_id):
        in_full = f"{sought.title} by {' and '.join(sought.authors)}"
        if not any(is_title_of(in_full, book.title, book.authors) for book in found):
            return None
    ids = {book.work_id for book in found}
    return _parse_uuid(ids.pop()) if len(ids) == 1 else None


def _handed_hint(session, given) -> str | None:
    """The `unknown_work` message for an id the catalog lacks, sent with the title of a book `find_books` handed
    over in this turn (GH #420): it names that book, so the model can send it again with the id it was given.

    The model has been seen to copy one character of a handed book's UUID wrong beside the right title. The tool
    never takes the other id itself: a title also fits a book of the same name that the model meant and got
    elsewhere, and a swap would present and clear holds on a book nobody sent. Only catalog data goes in the
    message: the handed book's title, authors and id.

    Args:
        session: The tool's session.
        given: The title sent with the unknown id.

    Returns:
        The message, when the folded title equals the title of exactly one handed book that the catalog still
        holds; else None, for the usual message. None without a query outside the search for ideas
        (`CHAT_IDEAS`), which alone keeps the handed books.
    """
    state = turn_context.search_state()
    handed = state.given() if state is not None else ()
    folded = fold_title(given)
    if not handed or not folded:
        return None
    named = {book.work_id: book for book in handed if fold_title(book.title) == folded}
    if len(named) != 1:
        return None
    ((work_id, book),) = named.items()
    if session.execute(select(Work.id).where(Work.id == work_id)).scalar_one_or_none() is None:
        return None
    by = f" by {_echo(', '.join(book.authors))}" if book.authors else ""
    return (
        f"No catalog book has this id. find_books handed over '{_echo(book.title)}'{by} as {work_id} in this turn:"
        " if that is the book you mean, send it again with that id. Otherwise use 'enrich_and_persist_work' for a"
        " discovery first."
    )


@mcp.tool()
def get_server_status() -> str:
    """Check if the Librarian MCP server is running and connected to DB."""
    try:
        with db_manager.get_session() as session:
            session.execute(select(1))
        return "Librarian MCP Server is online and DB connected."
    except Exception as e:
        return f"Librarian MCP Server error: {str(e)}"


# --- Candidate-pool ranking & exclusion (#125) --------------------------------------
# The pool that reaches the Critic must be relevance-ranked at every stage that limits:
# the old code joined works to the nearest tropes with an unordered `.limit()`, making
# pool membership arbitrary among every work sharing those tropes (how a thriller
# request retrieved We Are Legion). Negative targets make "less fantasy" a structural
# exclusion instead of a polite request. The pgvector statements are pg-only:
# compile-inspected in test_search_ranking.py, executed in test_internal_retrieval.py.

_POOL_NEAREST_TAGS = 20  # nearest tropes/styles feeding the pool (5 was a second collapse point)
_POOL_OVERFETCH = 3  # each arm over-fetches limit*3; exclusion/merge trims back to limit
_EXCLUDE_DEMOTE_DISTANCE = 0.35  # candidates this close to a negative rank below all clean ones
# untuned heuristic knob — real embedding-distance distributions should tune it (follow-up)

# GH #334, ADR-112: what the distance of a book in a wanted genre is multiplied by. On the
# design's measured case 0.9 put 5 books of the wanted genre in the top ten, 0.8 put 8 and 0.7
# all 10: 0.8 leaves room for books of other genres that fit the tropes best.
GENRE_FACTOR = 0.8

# GH #334, ADR-114: the part of a list that comes from the wanted genres, if enough of their books
# may be offered. The factor alone cannot see to it: a book that meets every style asked for is at
# distance 0, and no factor takes another book past it.
WANTED_SHARE = 0.5


def _trope_rank_select(query_vector, trope_ids, pool_limit: int, exclude_work_ids=None):
    """Works ranked by their best-matching trope: cosine distance to the query vector,
    penalized for low link relevance (relevance 1.0 → ×1, relevance 0.0 → ×2).
    embedding IS NOT NULL everywhere a distance is aggregated: an unembedded trope can't
    be semantically near anything, and a NULL distance surviving into min() would put a
    Python None into the score maps (relevance_score itself is NOT NULL by schema)."""
    score = func.min(Trope.embedding.cosine_distance(query_vector) * (2.0 - WorkTrope.relevance_score)).label("score")
    stmt = (
        select(WorkTrope.work_id, score)
        .join(Trope, Trope.id == WorkTrope.trope_id)
        .where(WorkTrope.trope_id.in_(trope_ids), Trope.embedding.isnot(None), Trope.status == TROPE_APPROVED)
    )
    if exclude_work_ids:
        stmt = stmt.where(WorkTrope.work_id.notin_(exclude_work_ids))
    return stmt.group_by(WorkTrope.work_id).order_by(score).limit(pool_limit)


def _genre_key_sql(tag: ColumnElement[str]) -> ColumnElement[str]:
    """`etl.genre_match.genre_key` in SQL; change both together."""
    return func.regexp_replace(func.lower(tag), "[^0-9a-z]", "", "g")


def _genre_carriers_select(keys: Sequence[str]) -> Select:
    """(work id, key) for each work with a genre tag that folds to one of ``keys``."""
    tag = func.unnest(Work.genres).column_valued("tag", joins_implicitly=True)
    # `works` first in FROM: `unnest(works.genres)` can only refer to a table before it.
    return select(Work.id, _genre_key_sql(tag).label("key")).select_from(Work).where(_genre_key_sql(tag).in_(keys))


def _latest_reads_select(user_id: UUID) -> Select:
    """(work id, latest finish date) for each work ``user_id`` has finished in any edition."""
    return (
        select(Edition.work_id, func.max(ReadingHistory.date_completed).label("last_read"))
        .join(ReadingHistory, ReadingHistory.edition_id == Edition.id)
        .where(ReadingHistory.user_id == user_id)
        .group_by(Edition.work_id)
    )


def _genre_trope_rank_select(
    query_vector: Sequence[float],
    trope_ids: Collection[UUID],
    wanted_ids: Collection[UUID],
    pool_limit: int | None,
    exclude_work_ids: Collection[UUID] = (),
) -> Select:
    """`_trope_rank_select` with the works of the wanted genres lifted into the pool (GH #334).

    A wanted work is reached by any of its tropes, not only the nearest ones (``trope_ids``),
    and its score is multiplied by `GENRE_FACTOR`. Any other work is reached and scored as in
    `_trope_rank_select`: a genre removes nothing. ``pool_limit`` None returns every work reached.

    Returns (work id, score, raw score). The score orders. The raw score is for exclusions
    (`_apply_exclusions`) and has no factor: the best link among the nearest tropes, which is
    `_trope_rank_select`'s score, or over all the work's tropes when it has none among them. A
    better link outside the nearest does not count, or it would keep a book that search drops.

    Each trope's distance is computed once (MATERIALIZED), not once per link: a common genre
    reaches thousands of links.
    """
    distances = (
        select(Trope.id, Trope.embedding.cosine_distance(query_vector).label("dist"))
        .where(Trope.embedding.isnot(None), Trope.status == TROPE_APPROVED)
        .cte("d")
        .prefix_with("MATERIALIZED", dialect="postgresql")
    )
    best = func.min(distances.c.dist * (2.0 - WorkTrope.relevance_score))
    wanted = WorkTrope.work_id.in_(wanted_ids)
    nearest = WorkTrope.trope_id.in_(trope_ids)
    score = (best * case((wanted, GENRE_FACTOR), else_=1.0)).label("score")
    raw_score = func.coalesce(best.filter(nearest), best).label("raw_score")
    stmt = (
        select(WorkTrope.work_id, score, raw_score)
        .select_from(WorkTrope)
        .join(distances, distances.c.id == WorkTrope.trope_id)
        .where(or_(nearest, wanted))
    )
    if exclude_work_ids:
        stmt = stmt.where(WorkTrope.work_id.notin_(exclude_work_ids))
    return stmt.group_by(WorkTrope.work_id).order_by(score, WorkTrope.work_id).limit(pool_limit)


def _neg_trope_distance_select(query_vector, work_ids):
    """Best (min) distance from each candidate's tropes to one negative target. Measured
    for EVERY candidate — no LIMIT; an exclusion check must never truncate."""
    return (
        select(WorkTrope.work_id, func.min(Trope.embedding.cosine_distance(query_vector)))
        .join(Trope, Trope.id == WorkTrope.trope_id)
        .where(WorkTrope.work_id.in_(work_ids), Trope.embedding.isnot(None), Trope.status == TROPE_APPROVED)
        .group_by(WorkTrope.work_id)
    )


def _merge_min(*score_maps: dict) -> dict:
    """Union score maps keeping the best (lowest) score per key."""
    merged: dict = {}
    for scores in score_maps:
        for key, value in scores.items():
            if key not in merged or value < merged[key]:
                merged[key] = value
    return merged


def _apply_exclusions(
    pos_scores: dict, neg_scores: dict, order_scores: dict | None = None, wanted: Collection = frozenset()
) -> list:
    """Order candidates by positive score. DROP any at least as close to a negative
    target as to the positives (ties go to the exclusion — user feedback wins); DEMOTE
    near-misses (within _EXCLUDE_DEMOTE_DISTANCE of a negative) below all clean ones.
    pos_scores carry the relevance penalty while neg distances are raw — deliberate
    asymmetry: weak positive evidence earns less protection from a user's exclusion.
    A candidate with no links in an exclusion's space has no measured distance and is
    kept un-demoted (fail-open by design — no evidence to measure).

    A search with genres (GH #334) orders by ``order_scores`` instead, in which the works in
    ``wanted`` are lifted, a wanted work first on a tie. Drop and demote stay on
    ``pos_scores``, so the lift protects no book from an exclusion."""
    order = pos_scores if order_scores is None else order_scores
    kept, demoted = [], []
    # Equal scores order by id: works sharing a tag score identically (GH #72), and the
    # cut at `limit` must not depend on the order rows happened to arrive in.
    for wid in sorted(pos_scores, key=lambda w: (order[w], w not in wanted, str(w))):
        neg = neg_scores.get(wid)
        if neg is None:
            kept.append(wid)
        elif neg <= pos_scores[wid]:
            continue
        elif neg <= _EXCLUDE_DEMOTE_DISTANCE:
            demoted.append(wid)
        else:
            kept.append(wid)
    return kept + demoted


def _fill_up(ranked: list, lifted: Collection, limit: int) -> list:
    """The books of a genre search with an exclusion (GH #334): every survivor of the lifted pool,
    and the best of the others only where those are fewer than ``limit``.

    The others are what the search without genres would return. Ranked against the lifted books
    outright, those clear of the exclusion would push out every wanted book that is a near miss.

    Args:
        ranked: The surviving books of both, in the final order, which is kept.
        lifted: The works of the lifted pool.
        limit: How many books the search may return.
    """
    others = [wid for wid in ranked if wid not in lifted]
    short = max(limit - (len(ranked) - len(others)), 0)
    taken = set(others[:short])
    return [wid for wid in ranked if wid in lifted or wid in taken]


def _short_of_wanted(listed: Collection[UUID], wanted: Collection[UUID], limit: int) -> int:
    """How many more wanted works a list of at most ``limit`` needs to hold `WANTED_SHARE`."""
    return math.ceil(limit * WANTED_SHARE) - sum(wid in wanted for wid in listed)


def _give_wanted_places(
    listed: Sequence[UUID], ranked: Sequence[UUID], wanted: Collection[UUID], near_misses: Collection[UUID], limit: int
) -> list[UUID]:
    """Bring wanted works into a list that is short of them (GH #334, ADR-114).

    Best first, each takes an empty place, or that of the lowest-ranked work that is not wanted,
    until the list holds `WANTED_SHARE` or none is left. A near miss of an exclusion never takes
    the place of a work clear of it: the exclusion is the reader's own word.

    Args:
        listed: The list as the scores alone make it, best first.
        ranked: ``listed`` and every wanted work that may be offered, in the final order: works
            clear of the exclusions before near misses.
        wanted: The works that carry a wanted genre.
        near_misses: The works close to an exclusion.
        limit: How many works the list may hold.

    Returns:
        The list in the order of ``ranked``. It is never shorter than ``listed``, and the works
        that stay keep their order.
    """
    already = set(listed)
    spare = [wid for wid in ranked if wid in wanted and wid not in already]
    chosen = list(listed)
    for wid in spare[: _short_of_wanted(listed, wanted, limit)]:
        if len(chosen) >= limit:
            # There is one: while the list is short of the share, not all of a full list is wanted.
            last = next(other for other in reversed(chosen) if other not in wanted)
            if wid in near_misses and last not in near_misses:
                break
            chosen.remove(last)
        chosen.append(wid)
    places = set(chosen)
    return [wid for wid in ranked if wid in places]


def _warm_embeddings(texts: list[str]) -> None:
    """GH #123: warm the embedding LRU before the session opens so in-session
    _get_embedding calls are cache hits, not network round-trips held under a pooled
    connection (the pool's 5+2 sizing depends on no embed calls inside sessions)."""
    for text in texts:
        try:
            get_cached_embedding(EMBED_MODEL, text)
        except Exception:  # noqa: BLE001 - warming is best-effort; the in-session call retries
            logger.warning("embed warm failed for %r — retrying in-session", text)


def _embed_style(text: str) -> list[float]:
    """A style request's embedding, in the space the tag embeddings are stored in."""
    return get_cached_embedding(EMBED_MODEL, text)


def _warm_tag_embeddings() -> None:
    """GH #72: before the session opens, make sure the vocabulary's book tags are embedded,
    so a free-text style request can be mapped to its nearest tag. A no-op until a work is
    tagged; best-effort after that (a failure leaves the request's styles unmatched)."""
    tag_embeddings.ensure_book_tag_embeddings(db_manager, lambda text: get_cached_embedding(EMBED_MODEL, text))


def _map_style_requests(session, embed, target_styles, exclude_styles):
    """The reader's style targets and exclusions as vocabulary tags: (targets, exclusions).

    None means the styles take no part in this search: no work is tagged, or a free-text
    request could not be mapped (tag embeddings not stored, or the request failed to embed).
    Style is read from tags only (ADR-087); there is nothing else to fall back to."""
    if not style_reads.any_tagged_work(session):
        return None
    try:
        return (
            style_reads.map_targets(session, target_styles or [], embed),
            style_reads.map_targets(session, exclude_styles or [], embed),
        )
    except style_reads.TagMappingError:
        logger.warning("style request could not be mapped to tags; styles left out of this search", exc_info=True)
        return None


def _exclusion_distances(
    session,
    trope_vectors: Sequence[Sequence[float]],
    styles: Sequence[style_reads.TargetMatch],
    work_ids: Sequence[UUID],
) -> dict[UUID, float]:
    """Each work's distance from the nearest exclusion. A work with nothing to measure (no trope,
    or an untagged work against a style) is absent, and is kept (fail-open)."""
    if not work_ids:
        return {}
    distances: dict[UUID, float] = {}
    for vector in trope_vectors:
        rows = session.execute(_neg_trope_distance_select(vector, work_ids)).all()
        distances = _merge_min(distances, dict(rows))
    # Style exclusions: a candidate is checked against its own tags.
    return _merge_min(distances, style_reads.exclusion_distances(session, styles, work_ids))


@dataclass(frozen=True)
class CatalogSearch:
    """What a catalog search found.

    Attributes:
        rows: The books, best first.
        unknown_genres: The genres asked for that no book carries, as they were spelled.
    """

    rows: list[dict]
    unknown_genres: list[str]


@dataclass(frozen=True)
class _GenreScope:
    """What the genres of a search come to in this catalog, for this reader (GH #334).

    Attributes:
        wanted: The works that carry one of them. Empty when no genre was named or none is
            known; the search is then the one without genres.
        recent: The works the reader finished too recently to be offered again. Held back while
            genres lift their kind: otherwise the reader's own recent reads rise with it and are
            dropped after the cut. Empty when ``wanted`` is.
        unknown: The genres no book carries, as they were spelled.
    """

    wanted: frozenset[UUID]
    recent: frozenset[UUID]
    unknown: list[str]


def _genre_scope(session, asked: Sequence[AskedGenre], user_id: UUID) -> _GenreScope:
    keys = list(dict.fromkeys(key for genre in asked for key in genre.keys))
    carriers = session.execute(_genre_carriers_select(keys)).all() if keys else []
    known = {key for _work_id, key in carriers}
    unknown = [genre.spelled for genre in asked if known.isdisjoint(genre.keys) and not genre.passed_over]
    if unknown:
        # A count only: a genre can be in the reader's own words.
        logger.info("catalog search: %d of %d genres asked for are on no book", len(unknown), len(asked))
    if not carriers:
        return _GenreScope(frozenset(), frozenset(), unknown)
    last_read = session.execute(_latest_reads_select(user_id)).all()
    return _GenreScope(
        wanted=frozenset(work_id for work_id, _key in carriers),
        recent=frozenset(work_id for work_id, finished in last_read if not reread_eligibility(finished)[0]),
        unknown=unknown,
    )


def search_catalog(
    target_tropes: list[str],
    target_styles: list[str] | None = None,
    limit: int = 10,
    exclude_tropes: list[str] | None = None,
    exclude_styles: list[str] | None = None,
    target_genres: list[str] | None = None,
) -> CatalogSearch:
    """The search behind `search_internal_database`, which also takes genres (GH #334).

    Books in a wanted genre move up, and are reached even when none of their tropes is among
    the nearest. No book is ruled out for its genres, and genres alone do not search. With no
    genre named, or none that any book carries, every ranking statement is the one
    `search_internal_database` issues.

    At least `WANTED_SHARE` of ``limit`` comes from the wanted genres, if they have enough books
    that may be offered. Where the scores alone give them fewer places, their best other books
    take the last ones (`_give_wanted_places`), however far those are from the targets. A list
    that holds the share is left as it is.

    With an exclusion, the same search without genres is worked out too (its trope statement and
    its style cut). A book it ranks is judged on the score it has there, so a book it drops stays
    dropped. Where fewer than ``limit`` of the books the genres lifted survive, the books it
    returns fill the places left, but for the reader's recent reads.

    Args:
        target_tropes: What the book should have, as free text.
        target_styles: Style tags or free text.
        limit: How many books to return at most.
        exclude_tropes: What the book must not have.
        exclude_styles: Styles the book must not have.
        target_genres: Genre tags, matched as `etl.genre_match.asked_genres` reads them.

    Returns:
        The rows, and the genres that matched nothing.
    """
    limit = max(int(limit), 0)
    if limit == 0:
        return CatalogSearch(rows=[], unknown_genres=[])
    _warm_embeddings([*(target_tropes or []), *(target_styles or []), *(exclude_tropes or []), *(exclude_styles or [])])
    if target_styles or exclude_styles:
        _warm_tag_embeddings()
    asked = asked_genres(target_genres)

    with db_manager.get_session() as session:
        tm = TropeManager(session=session)
        pool_limit = max(limit, 1) * _POOL_OVERFETCH
        user_id = get_required_user_id()

        # The pitch-memory rule (#163: on the list, dismissed, or pitched within the
        # cooldown) is applied at the ranking source: a held-back title must not be
        # retrievable by Critic-direct search, and it must not consume a result slot ahead
        # of the limit (#125 follow-up).
        suggested = list(pitches.excluded_work_ids(session, user_id=user_id))
        genres = _genre_scope(session, asked, user_id)
        held_back = [*suggested, *genres.recent]

        # `plain_scores` is the pool of the search without genres. With genres it is needed only
        # when an exclusion is given, and it keeps the recent reads: held back there too, the
        # places they leave would let in books, and scores, that search does not have.
        plain_scores: dict[UUID, float] = {}
        plain_needed = not genres.wanted or bool(exclude_tropes or exclude_styles)
        lifted_scores: dict[UUID, float] = {}
        raw_scores: dict[UUID, float] = {}

        # 1. Trope arm — ranked into the pool.
        trope_ids: list[UUID] = []
        if target_tropes:
            embeddings = [tm._get_embedding(t) for t in target_tropes]
            avg_vector = np.mean(embeddings, axis=0).tolist()
            trope_ids = [
                t.id
                for t in session.query(Trope)
                .filter(Trope.embedding.isnot(None), Trope.status == TROPE_APPROVED)
                .order_by(Trope.embedding.cosine_distance(avg_vector))
                .limit(_POOL_NEAREST_TAGS)
                .all()
            ]
            if trope_ids and plain_needed:
                rows = session.execute(_trope_rank_select(avg_vector, trope_ids, pool_limit, suggested)).all()
                plain_scores = _merge_min(plain_scores, dict(rows))
            if trope_ids and genres.wanted:
                rows = session.execute(
                    _genre_trope_rank_select(avg_vector, trope_ids, genres.wanted, pool_limit, held_back)
                ).all()
                lifted_scores = _merge_min(lifted_scores, {wid: score for wid, score, _raw in rows})
                raw_scores = _merge_min(raw_scores, {wid: raw for wid, _score, raw in rows})

        # 2. Style arm — ranked into the pool. A work is scored by how many of the requested
        # styles its tags carry, as a distance on the trope arm's scale (style_vocab/reads.py).
        # An untagged work has no style and takes no part in this arm.
        tag_requests = None
        cut_by_style: list[tuple[UUID, float, float]] = []
        if target_styles or exclude_styles:
            tag_requests = _map_style_requests(session, _embed_style, target_styles, exclude_styles)
        if tag_requests is not None and tag_requests[0]:
            if genres.wanted:
                ranked = style_reads.rank_tagged_works_for_genres(
                    session,
                    tag_requests[0],
                    pool_limit,
                    suggested,
                    wanted_ids=genres.wanted,
                    factor=GENRE_FACTOR,
                    recent_ids=genres.recent,
                )
                lifted_scores = _merge_min(lifted_scores, {wid: score for wid, _raw, score in ranked.lifted})
                raw_scores = _merge_min(raw_scores, {wid: raw for wid, raw, _score in ranked.lifted})
                cut_by_style = ranked.cut_wanted
                if plain_needed:
                    plain_scores = _merge_min(plain_scores, dict(ranked.today))
            else:
                ranked = style_reads.rank_tagged_works(session, tag_requests[0], pool_limit, suggested)
                plain_scores = _merge_min(plain_scores, dict(ranked))

        if genres.wanted:
            # The books that search would return are ranked as well, to fill places the lifted pool
            # leaves empty: an exclusion can fall on all of it (a genre whose books share a trope).
            others = {wid: score for wid, score in plain_scores.items() if wid not in genres.recent}
            order_scores = {
                wid: score * GENRE_FACTOR if wid in genres.wanted else score for wid, score in others.items()
            } | lifted_scores
            # A book that search ranks is judged on the score it has there.
            pos_scores = raw_scores | others
        else:
            order_scores = pos_scores = plain_scores

        if not pos_scores:
            return CatalogSearch(rows=[], unknown_genres=genres.unknown)

        # 3. Negative targets: best distance from each candidate to each exclusion.
        avoided_tropes = [tm._get_embedding(text) for text in exclude_tropes or []]
        avoided_styles = tag_requests[1] if tag_requests is not None else []
        neg_scores = _exclusion_distances(session, avoided_tropes, avoided_styles, list(pos_scores))

        ranked_ids = _apply_exclusions(pos_scores, neg_scores, order_scores, genres.wanted)
        if genres.wanted:
            ranked_ids = _fill_up(ranked_ids, raw_scores, limit)
        ordered_ids = ranked_ids[:limit]

        # 4. The wanted genres' share. The books for it are often in the pool already, but each arm
        # cut that before the share was known: for a rare genre, or styles alone, it can hold too few.
        # So what the cuts left out is read as well. A list that holds the share never comes this
        # far, and costs nothing more.
        if genres.wanted and _short_of_wanted(ordered_ids, genres.wanted, limit) > 0:
            all_scores = _merge_min(lifted_scores, {wid: score for wid, _raw, score in cut_by_style})
            all_raw = _merge_min(raw_scores, {wid: raw for wid, raw, _score in cut_by_style})
            if trope_ids:
                rows = session.execute(
                    _genre_trope_rank_select(avg_vector, trope_ids, genres.wanted, None, held_back)
                ).all()
                all_scores = _merge_min(all_scores, {wid: score for wid, score, _raw in rows})
                all_raw = _merge_min(all_raw, {wid: raw for wid, _score, raw in rows})
            # A listed book keeps the score it is listed on, and so its place among the others.
            order_scores = {wid: score for wid, score in all_scores.items() if wid in genres.wanted} | {
                wid: order_scores[wid] for wid in ordered_ids
            }
            # A book already judged against the exclusions keeps the score it was judged on: over both
            # whole arms it can have a better one than the search without genres drops it on.
            judged = all_raw | pos_scores
            unmeasured = [wid for wid in order_scores if wid not in pos_scores]
            neg_scores = _merge_min(
                neg_scores, _exclusion_distances(session, avoided_tropes, avoided_styles, unmeasured)
            )
            ranked_ids = _apply_exclusions(
                {wid: judged[wid] for wid in order_scores}, neg_scores, order_scores, genres.wanted
            )
            near_misses = {wid for wid, distance in neg_scores.items() if distance <= _EXCLUDE_DEMOTE_DISTANCE}
            ordered_ids = _give_wanted_places(ordered_ids, ranked_ids, genres.wanted, near_misses, limit)

        if not ordered_ids:
            return CatalogSearch(rows=[], unknown_genres=genres.unknown)

        # 5. Final retrieval; restore the ranked order.
        works = (
            session.query(Work)
            .options(
                joinedload(Work.contributors).joinedload(WorkContributor.author),
                # one extra query for all the works' tropes, however many works (no N+1)
                selectinload(Work.tropes).joinedload(WorkTrope.trope),
            )
            .filter(Work.id.in_(ordered_ids))
            .all()
        )
        works_by_id = {w.id: w for w in works}
        rows = [
            {
                "id": str(w.id),
                "title": w.title,
                "authors": [c.author.name for c in w.contributors],
                "genres": w.genres,
                "description": w.description,
                "tropes": tool_trope_names(w),
                **({"in_wanted_genres": wid in genres.wanted} if genres.wanted else {}),
            }
            for wid in ordered_ids
            if (w := works_by_id.get(wid)) is not None
        ]
        return CatalogSearch(rows=rows, unknown_genres=genres.unknown)


@mcp.tool()
def search_internal_database(
    target_tropes: list[str],
    target_styles: list[str] = None,
    limit: int = 10,
    exclude_tropes: list[str] = None,
    exclude_styles: list[str] = None,
) -> list[dict]:
    """
    pgvector similarity search across tropes and literary styles, relevance-ranked.
    target_styles and exclude_styles may be exact style tags from the approved list
    (e.g. "Fast-Paced", "Dry", "First-Person") or free text; exact tags match best.
    exclude_tropes/exclude_styles are NEGATIVE targets (session constraints like
    "less fantasy", "nothing gory"): candidates closer to a negative than to the
    positive targets are dropped; near-misses rank below all clean candidates.
    Results never include books on the reader's To Read list, books they marked
    Not for me, or books pitched to them recently.
    """
    rows = search_catalog(target_tropes, target_styles, limit, exclude_tropes, exclude_styles).rows
    turn_context.note_found(rows)
    return rows


# --- Tools offered only with CHAT_GENRE_SEARCH on (GH #334, ADR-112) -------------------------------
# Each takes the place of an existing tool under that tool's name, so the model sees one tool that
# can do more. They are not registered with FastMCP, whose server follows no switch.


def _offered_as(original: Callable, description: str) -> Callable[[Callable], Callable]:
    """Name a switched variant after the tool it replaces, and give it its description."""

    def rename(variant: Callable) -> Callable:
        variant.__name__ = variant.__qualname__ = original.__name__
        variant.__doc__ = description
        return variant

    return rename


# Added to each search tool's own description, which stays as it is.
_TARGET_GENRES_DOC = """
target_genres: kinds of book the reader wants, as genre tags ("History"). Books carrying one
move up; nothing is removed, and genres alone do not search. in_wanted_genres on a result
says whether it carries one."""


@_offered_as(search_internal_database, inspect.getdoc(search_internal_database) + _TARGET_GENRES_DOC)
def search_internal_database_with_genres(
    target_tropes: list[str],
    target_styles: list[str] = None,
    limit: int = 10,
    exclude_tropes: list[str] = None,
    exclude_styles: list[str] = None,
    target_genres: list[str] | None = None,
) -> list[dict]:
    rows = search_catalog(target_tropes, target_styles, limit, exclude_tropes, exclude_styles, target_genres).rows
    turn_context.note_found(rows)
    return rows


def _as_limit(value, default: int) -> int:
    """A model-supplied `limit` as a non-negative int. Models send null, strings and floats
    where an integer belongs; none of those may raise into the agent loop."""
    if isinstance(value, bool):
        return default
    try:
        return max(int(value), 0)
    except (TypeError, ValueError):
        return default


_LIST_POOL = 200  # most recently saved entries get_to_read_list ranks


TROPES_PER_TOOL_ITEM = 5
# Catalog trope names run 10-40 characters. A longer one is left out (never cut: a cut
# name would not match the catalog when the Librarian copies it into because_tropes).
MAX_TOOL_TROPE_CHARS = 60


def tool_trope_names(work) -> list[str]:
    """The trope names a tool returns for a book (GH #68): the top ones in the same order
    the To Read card shows them (`ranked_tropes`), as the catalog spells them, so the
    Librarian can copy them into a pick's `because_tropes` and have them match.

    Genre and mood fallback rows are left out by the one structural predicate
    (`is_fallback_trope_name`, never by `justification`: real tropes lack one too), as are
    junk names. `work.tropes` must be eager-loaded with `WorkTrope.trope`."""
    names: list[str] = []
    for link in ranked_tropes(work.tropes):
        name = link.trope.name
        if len(name) > MAX_TOOL_TROPE_CHARS or is_fallback_trope_name(name, work.genres, work.moods) is not False:
            continue
        names.append(name)
        if len(names) == TROPES_PER_TOOL_ITEM:
            break
    return names


def _vibe_options() -> list:
    """Eager loads for everything `_vibe_score` reads on a work."""
    return [
        selectinload(Work.tropes).joinedload(WorkTrope.trope),
    ]


def _vibe_score(work, trope_vec, style_vec, tag_vecs=None) -> float:
    """How well a work matches target vectors: the dot product (cosine similarity for
    normalized embeddings) of each target with the mean of the work's trope embeddings and
    with its style vector. A target that is None, or a work with nothing embedded on that
    side, contributes 0.

    `tag_vecs` (`style_reads.work_tag_vectors`) holds the style vector of each tagged work;
    a work that is not in it has no style (GH #72, ADR-087)."""
    score = 0.0
    if trope_vec is not None:
        trope_vecs = [
            np.array(wt.trope.embedding)
            for wt in work.tropes
            if wt.trope.embedding is not None and wt.trope.status == TROPE_APPROVED
        ]
        if trope_vecs:
            score += float(np.dot(trope_vec, np.mean(trope_vecs, axis=0)))
    if style_vec is not None and tag_vecs:
        tag_vec = tag_vecs.get(work.id)
        if tag_vec is not None:
            score += float(np.dot(style_vec, tag_vec))
    return score


@mcp.tool()
def get_to_read_list(target_tropes: list[str], target_styles: list[str] = None, limit: int = 5) -> list[dict]:
    """The books waiting on the reader's To Read list (saved, not yet started), ranked by
    similarity to the target tropes and styles. Use it when the reader asks what is on their
    list or wants help choosing what to read next from it. Pass empty lists to get the most
    recently saved. Each item: {id (the work id), title, justification, saved_at, tropes}.
    tropes is that book's top catalog tropes: when you present the book, copy the ones that
    fit into its because_tropes, spelled exactly."""
    user_id = get_required_user_id()
    limit = _as_limit(limit, 5)
    target_tropes = [t for t in (target_tropes or []) if isinstance(t, str) and t.strip()]
    target_styles = [t for t in (target_styles or []) if isinstance(t, str) and t.strip()]
    ranking = bool(target_tropes or target_styles)
    # GH #123: warm before the session opens, so in-session embedding calls are cache hits.
    _warm_embeddings([*target_tropes, *target_styles])
    if target_styles:
        _warm_tag_embeddings()

    with db_manager.get_session() as session:
        query = (
            session.query(ToRead)
            .filter(ToRead.user_id == user_id, ToRead.state == "saved")
            .order_by(ToRead.created_at.desc(), ToRead.id)
        )
        if ranking:
            # Ranking reads every candidate's trope and style embeddings: bound the pool. An
            # import can put hundreds of books on the list.
            work = joinedload(ToRead.work).options(*_vibe_options())
            entries = query.options(work, joinedload(ToRead.suggestion)).limit(_LIST_POOL).all()
            try:
                tm = TropeManager(session=session)
                trope_vec = np.mean([tm._get_embedding(t) for t in target_tropes], axis=0) if target_tropes else None
                style_vec = np.mean([_embed_style(t) for t in target_styles], axis=0) if target_styles else None
            except Exception:  # noqa: BLE001 - degrade to newest-first, never fail the turn
                logger.warning("get_to_read_list could not embed the targets; returning newest first")
            else:
                tag_vecs = (
                    style_reads.work_tag_vectors(session, [e.work_id for e in entries]) if style_vec is not None else {}
                )
                # sorted() is stable: equal scores keep the newest-saved-first order.
                entries = sorted(
                    entries, key=lambda e: _vibe_score(e.work, trope_vec, style_vec, tag_vecs), reverse=True
                )
        else:
            work = joinedload(ToRead.work).selectinload(Work.tropes).joinedload(WorkTrope.trope)
            entries = query.options(work, joinedload(ToRead.suggestion)).limit(limit).all()
        return [
            {
                "id": str(e.work_id),
                "title": e.work.title,
                "justification": e.suggestion.justification if e.suggestion else None,
                "saved_at": e.created_at.isoformat(),
                "tropes": tool_trope_names(e.work),
            }
            for e in entries[:limit]
        ]


_RECALL_POOL = 200  # most recent pitch rows considered by recall_pitches


@mcp.tool()
def recall_pitches(description: str, limit: int = 5) -> list[dict]:
    """Find books you pitched to this reader before, best match to a description first. Use
    it when the reader refers to an earlier recommendation ("that heist book you suggested a
    while back"). It also returns books pitched recently and books the reader marked Not for
    me, which the candidate tools hold back.

    Each item: {work_id, title, authors, justification, pitched_at, status, on_list, tropes}.
    status is "pitched" or "dismissed". A "dismissed" book is one the reader said was not
    for them: say so instead of offering it again. on_list is true when the book is on their
    To Read list. tropes is that book's top catalog tropes: if you present the book again,
    copy the ones that fit into its because_tropes, spelled exactly.

    Args:
        description: What the reader remembers about the book, in a few words.
        limit: How many matches to return.
    """
    user_id = get_required_user_id()
    limit = _as_limit(limit, 5)
    description = description.strip()[:500] if isinstance(description, str) else ""
    if description:
        _warm_embeddings([description])

    with db_manager.get_session() as session:
        rows = (
            session.query(Suggestions)
            .filter(Suggestions.user_id == user_id)
            .options(joinedload(Suggestions.work).options(*_vibe_options()))
            .order_by(Suggestions.suggested_at.desc(), Suggestions.id.desc())
            .limit(_RECALL_POOL)
            .all()
        )
        latest: dict[UUID, Suggestions] = {}
        for row in rows:
            latest.setdefault(row.work_id, row)  # newest first, so the first seen is the latest verdict
        ranked = list(latest.values())
        if description and ranked:
            try:
                vec = np.array(TropeManager(session=session)._get_embedding(description))
            except Exception:  # noqa: BLE001 - recall degrades to newest-first, never fails the turn
                logger.warning("recall_pitches could not embed the description; returning newest first")
            else:
                ranked = sorted(ranked, key=lambda r: _vibe_score(r.work, vec, vec), reverse=True)
        on_list = toread.active_work_ids(session, user_id=user_id)
        return [
            {
                "work_id": str(r.work_id),
                "title": r.work.title,
                "authors": [c.author.name for c in r.work.contributors if c.role == "Author"],
                "justification": r.justification,
                "pitched_at": r.suggested_at.isoformat(),
                "status": "dismissed" if r.status == "Dismissed" else "pitched",
                "on_list": r.work_id in on_list,
                "tropes": tool_trope_names(r.work),
            }
            for r in ranked[:limit]
        ]


def get_excluded_work_ids() -> set[str]:
    """Work ids that must not be offered to the current user as fresh candidates (the one
    rule in pitches.service.excluded_work_ids, GH #163): books on their To Read list, books
    whose latest verdict is Not for me, and books pitched within the cooldown. A
    curation-layer helper (candidates.py), not an MCP tool — the LLM never needs it
    directly."""
    user_id = get_required_user_id()
    with db_manager.get_session() as session:
        return {str(wid) for wid in pitches.excluded_work_ids(session, user_id=user_id)}


# The re-read rule and the history matcher live with the pitch rules (pitches.service), where
# the chat rows use them too; these names are what the tools and the eval suite import.
reread_eligibility = pitches.reread_eligibility


def reading_history_select(user_id: UUID, work_ids: Collection[UUID]) -> Select:
    """(date completed, rating, work id, work title) of every read `user_id` logged on any of
    `work_ids`. Column-explicit, and scoped to that one reader in the statement itself."""
    return (
        select(ReadingHistory.date_completed, ReadingHistory.user_rating, Work.id, Work.title)
        .select_from(ReadingHistory)
        .join(Edition, Edition.id == ReadingHistory.edition_id)
        .join(Work, Work.id == Edition.work_id)
        .where(ReadingHistory.user_id == user_id, Edition.work_id.in_(work_ids))
    )


@mcp.tool()
def check_reading_history(title: str, author: str) -> dict:
    """Checks if a book has been read and determines re-read eligibility."""
    # The book is found by the catalog's own rule (GH #285): compared exactly, a reader whose
    # import stored "Fourth Wing (The Empyrean, #1)" was told "Unread" for "Fourth Wing". EVERY
    # work the title and author name is read, not the one best match: until duplicate works
    # are merged a reader's history can sit on either copy, and the tool always read across
    # all works with the pair asked for.
    if not _valid_name(title) or not _valid_name(author):
        return {
            "status": "Error",
            "error": "title and author must be non-empty strings of at most 500 characters. Nothing was looked up.",
        }
    user_id = get_required_user_id()
    with db_manager.get_session() as session:
        work_ids = two_phase.find_existing_works(session, title, author)
        reads = session.execute(reading_history_select(user_id, work_ids)).all() if work_ids else []
        reads = [tuple(read) for read in reads]
    if not reads:
        return {"status": "Unread", "is_re_read_candidate": True}
    # The latest read decides. When two copies hold it, the better match is named
    # (`find_existing_works` lists the work spelled as asked first), a rated row before an
    # unrated one.
    best_first = {work_id: position for position, work_id in enumerate(work_ids)}
    completed, rating, _work_id, stored_title = min(
        reads, key=lambda read: (-read[0].toordinal(), best_first[read[2]], read[1] is None)
    )
    is_candidate, years_since = reread_eligibility(completed)
    return {
        "status": "Read",
        # The catalog's title, so the model sees which book the read is on.
        "title": stored_title,
        "date_completed": completed.isoformat(),
        "years_since_completion": round(years_since, 2),
        "is_re_read_candidate": is_candidate,
        "rating": rating,
        # Distinct dates: one read recorded on both copies of a duplicate pair is one read.
        # It is a count of DATES, not of reads: a read stored as a year only (1 January, see
        # update_reading_status) on one copy and with its exact date on the other counts as
        # two, and the number can differ from `add_read_event`'s `read_number`, which counts
        # the rows of one work.
        "times_read": len({read[0] for read in reads}),
    }


@mcp.tool()
def check_availability(title: str, author: str) -> dict:
    """Check library + retail availability for a book and return where to get it. Use when
    recommending a title or when the user asks where/how to read it. Returns {title, author,
    libraries: [{library, slug, formats:[{format, available, copies_available, copies_owned,
    holds_ratio, wait_days}]}], links:[{kind,label,url}], note}. 'libraries' is the user's
    saved Libby systems with live availability; 'links' (Libby/Hoopla/Bookshop/Amazon) is
    always present. Narrate it naturally; never paste the raw dict."""
    if not _valid_name(title) or not _valid_name(author):
        return {
            "title": title,
            "author": author,
            "libraries": [],
            "links": [],
            "note": "Error: title and author must be non-empty strings.",
        }
    user_id = get_required_user_id()  # before try: unset context must raise, not soft-fail (ADR-048)
    libraries: list[dict] = []
    note = ""
    with db_manager.get_session() as session:
        libs = [
            {"slug": r.library_slug, "name": r.display_name}
            for r in session.query(UserLibrary)
            .filter(UserLibrary.user_id == user_id, UserLibrary.provider == "libby")
            .order_by(UserLibrary.sort_order)
            .all()
        ]
    if not libs:
        note = "No libraries saved — the reader can add theirs in Settings."
    try:
        availability = availability_service.batch_availability(db_manager, libs, [(title, author)])
    except Exception as exc:  # noqa: BLE001 - never throw into the agent loop
        logger.warning("check_availability batch lookup failed for %r by %r: %s", title, author, exc)
        availability = {(lib["slug"], title, author): None for lib in libs}
    for lib in libs:
        formats = availability.get((lib["slug"], title, author))
        if formats is None:
            logger.warning(
                "check_availability lookup failed for %r by %r at %r",
                title,
                author,
                lib.get("name"),
            )
        elif formats:
            libraries.append({"library": lib["name"], "slug": lib["slug"], "formats": formats})
    links = build_links(title, author, libraries=libs)
    if libs and not libraries and not note:
        note = "Couldn't confirm live availability — offer the search links."
    return {"title": title, "author": author, "libraries": libraries, "links": links, "note": note}


@mcp.tool()
def get_read_status(work_ids: list[str]) -> dict:
    """Batch read-status for the current user across many works (one query). For each given
    work id: {"status": "Read"|"Unread", "last_read": ISO|None, "years_since": float|None,
    "is_re_read_candidate": bool, "rating": int|None}. Works with no read row are "Unread".
    Used by the recommendation curation to annotate candidates without N per-title calls."""
    user_id = get_required_user_id()
    by_uuid: dict = {}
    for wid in work_ids:
        u = _parse_uuid(wid)
        if u is not None:
            by_uuid[u] = wid
    result: dict[str, dict] = {
        wid: {
            "status": "Unread",
            "last_read": None,
            "years_since": None,
            "is_re_read_candidate": True,
            "rating": None,
        }
        for wid in work_ids
    }
    if not by_uuid:
        return result
    with db_manager.get_session() as session:
        rows = (
            session.query(ReadingHistory, Edition.work_id)
            .join(Edition)
            .filter(Edition.work_id.in_(list(by_uuid.keys())), ReadingHistory.user_id == user_id)
            .order_by(ReadingHistory.date_completed.desc())
            .all()
        )
        seen: set = set()
        for rh, work_uuid in rows:
            if work_uuid in seen:  # rows are date-desc; first per work is the latest read
                continue
            seen.add(work_uuid)
            is_candidate, years_since = reread_eligibility(rh.date_completed)
            result[by_uuid[work_uuid]] = {
                "status": "Read",
                "last_read": rh.date_completed.isoformat(),
                "years_since": round(years_since, 2),
                "is_re_read_candidate": is_candidate,
                "rating": rh.user_rating,
            }
    return result


@mcp.tool()
def get_recommendation_candidates(
    target_tropes: list[str],
    target_styles: list[str] | None = None,
    limit: int = 10,
    exclude_tropes: list[str] | None = None,
    exclude_styles: list[str] | None = None,
) -> dict:
    """Read-status-aware, novelty-balanced candidates for a recommendation. Returns
    {"candidates":[{id,title,authors,genres,description,tropes,read_status,last_read,rating}],
    "has_unread","unread_count","reread_count"}. candidates is unread-first and excludes books
    finished <2y ago, books on the reader's To Read list, books they marked Not for me, and
    books pitched to them recently. tropes is that book's top catalog tropes (empty while a
    new book is still being analysed): when you present the book, copy the ones that drove
    the match into its because_tropes, spelled exactly.
    ALWAYS pass the user's session constraints ("less fantasy", "nothing gory") as
    exclude_tropes/exclude_styles — matching candidates are structurally dropped.
    If has_unread is false, delegate to the Explorer for a fresh discovery.
    This is the Critic's primary catalog tool."""
    from agentic_librarian.agents.candidates import curate_candidates

    return curate_candidates(
        target_tropes, target_styles, limit=limit, exclude_tropes=exclude_tropes, exclude_styles=exclude_styles
    )


@_offered_as(
    get_recommendation_candidates,
    inspect.getdoc(get_recommendation_candidates)
    + _TARGET_GENRES_DOC
    + " unknown_genres lists genres no book carries.",
)
def get_recommendation_candidates_with_genres(
    target_tropes: list[str],
    target_styles: list[str] | None = None,
    limit: int = 10,
    exclude_tropes: list[str] | None = None,
    exclude_styles: list[str] | None = None,
    target_genres: list[str] | None = None,
) -> dict:
    from agentic_librarian.agents.candidates import curate_candidates

    return curate_candidates(
        target_tropes,
        target_styles,
        limit=limit,
        exclude_tropes=exclude_tropes,
        exclude_styles=exclude_styles,
        target_genres=target_genres,
    )


_READING_STATUSES = ("read", "reading")
ASK_FORMAT_REPLY = "Ask the reader which format (ebook, audiobook, paperback, hardcover), then call again with format."
# GH #429: the model guessed a format and would offer the same guess for a yes. An open question
# gets the reader's own answer, which the next call may carry in any wording (`format_asks`).
SET_ASIDE_FORMAT_REPLY = (
    "Nothing was written: the reader has not said which format they are reading this book in. Ask them an open"
    " question that names the four formats (ebook, audiobook, paperback, hardcover); do not offer a guess for them"
    " to confirm. Then call again with the format they name."
)
# GH #429 (owner, 30 Dec 2026): a finished read whose format the reader did not name is logged at once with none.
# A question per book would make logging past reads a chore, and a read left unlogged until it is answered is lost.
NO_FORMAT_NOTE = (
    " The tool did not write a format for this read: it is logged without one. Do not ask the reader for it. If they"
    " say which format it was (ebook, audiobook, paperback, hardcover), call again with that format and the same date"
    " to add it, or they can add it on their History page."
)
FORMAT_ADDED_REPLY = "'{title}' was logged as completed {date} without a format; it is now logged as {fmt}."


def _not_saved(*, rating: int | None, notes: str | None) -> str:
    """After a format was added to an existing read: what else the call carried and was NOT written (GH #429)."""
    what = " and ".join(name for name, value in (("rating", rating), ("notes", notes)) if value is not None)
    if not what:
        return ""
    verb, pronoun = ("was", "it") if what == "rating" else ("were", "them")
    return (
        f" The {what} sent with this call {verb} NOT saved: only the existing read's format was changed; the reader"
        f" can set {pronoun} on their History page."
    )


_ASK_REPLIES = (ASK_FORMAT_REPLY, SET_ASIDE_FORMAT_REPLY)


def _as_year(value: object) -> int | None:
    """A model-supplied `year` as an int, or None when it is not one. The declaration says integer, and
    models send "2025" all the same; `api/to_read.py` takes that form too. Its range is not checked."""
    if isinstance(value, str):
        text = value.strip()
        # isdecimal, not isdigit: "²" is a digit to str but not a number to int()
        return int(text) if len(text) == 4 and text.isdecimal() else None
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _valid_name(value, max_len: int = 500) -> bool:
    """Non-empty string within length bounds — for agent-supplied titles/authors (SEC-002)."""
    return isinstance(value, str) and bool(value.strip()) and len(value) <= max_len


def _reader_named_a_format(titles: Sequence[str]) -> bool:
    """Whether the message the reader just sent speaks of a format (`format_match.mentions_format`); a format word
    inside the book's title does not count."""
    texts = _dismissal_texts()
    return bool(texts) and mentions_format(texts[0], titles)


def _entry_format(session, *, user_id: UUID, work_id: UUID) -> str | None:
    """The format on the reader's active To Read entry for the work, or None (GH #429, ADR-142).

    Trusted as the reader's for a finished read: it is set at Start reading, on the To Read page by the reader, or in
    chat, where since PR #430 a format the reader did not name is set aside and asked about once. Residual: no column
    records who chose it, and a chat start from before PR #430 could have stored a model's guess."""
    entry = toread.active_entry(session, user_id=user_id, work_id=work_id)
    return canonical_format(entry.format) if entry is not None else None


def _reader_format(
    passed: str | None, titles: Sequence[str], *, user_id: UUID, work_id: UUID
) -> tuple[str | None, str | None]:
    """The format a start or a finished read may take from the call (GH #429).

    The model passed a format nobody named to get the call through. In a chat turn the tool sets
    a passed format aside only when the message the reader just sent (`_dismissal_texts`) says
    nothing about a format (`format_match.mentions_format`) and the tool has not already told the
    model to ask the reader the format of this book in an earlier turn of this conversation
    (`format_asks.asked_before`): it asks at most once per book per server instance. When the reader's message does
    mention a format, the model's reading of it stands, as before. Outside a turn (the CLI,
    scripts) there is no reader message, and the format passed is taken as before.

    Args:
        passed: The canonical format the model passed, or None.
        titles: The book's title as the model sent it and as the catalog has it; a format word
            inside it is not the reader speaking of a format.
        user_id: The reader.
        work_id: The book being started.

    Returns:
        (the format to use, or None when it was set aside or none was passed; the format that was
        set aside, or None).
    """
    if passed is None or not turn_context.in_turn():
        return passed, None
    if _reader_named_a_format(titles):
        return passed, None
    conversation_id, turn_id = turn_context.get_turn()
    if format_asks.asked_before(user_id=user_id, conversation_id=conversation_id, turn_id=turn_id, work_id=work_id):
        return passed, None
    return None, passed


def _start_reading(
    session, *, user_id: UUID, work_id: UUID, title: str, fmt: str | None, set_aside: str | None = None
) -> tuple[str, str | None]:
    """Move the reader's entry for a work to 'reading', putting the book on the list first
    if it is not there. Writes nothing when no format is known. Never writes history.

    GH #304: the work gets an edition in the chosen format in the same transaction.

    Args:
        set_aside: The format that was passed and set aside (`_reader_format`). The entry's format
            is used only when it is that same one: an older format on the entry ("restart it as an
            audiobook this time", then "yes please") must not beat the one the model read from the
            reader, so with any other the reader is asked (`SET_ASIDE_FORMAT_REPLY`), once.

    Returns:
        (the reply, the format whose edition this call created or None). The caller queues
        that edition's fill once the session has committed (`edition_fill.request`).
    """
    entry = toread.active_entry(session, user_id=user_id, work_id=work_id)
    if entry is not None and entry.state == "reading":
        return f"'{title}' is already marked as reading.", None
    on_entry = canonical_format(entry.format) if entry is not None else None
    if set_aside is not None and on_entry != set_aside:
        return SET_ASIDE_FORMAT_REPLY, None
    chosen = fmt or on_entry
    if chosen is None:
        return ASK_FORMAT_REPLY, None
    if entry is None:
        pitch = pitches.latest_pitch(session, user_id=user_id, work_id=work_id)
        entry, _created = toread.save(
            session, user_id=user_id, work_id=work_id, source="chat", suggestion_id=pitch.id if pitch else None
        )
    toread.start(session, user_id=user_id, entry_id=entry.id, fmt=chosen)
    edition_created = edition_fill.ensure(session, work_id=work_id, fmt=chosen)
    reply = f"Marked '{title}' as reading ({chosen}). It is under Reading now on the To Read list."
    return reply, chosen if edition_created else None


def _note_format_ask(reply: str, *, user_id: UUID, work_id: UUID) -> None:
    """After a start in a chat turn: remember that the model was told to ask the reader the format of this
    book (`format_asks`), or forget it once the book is under Reading. Ids only, never the reader's words."""
    conversation_id, turn_id = turn_context.get_turn()
    if reply in _ASK_REPLIES:
        format_asks.note_asked(user_id=user_id, conversation_id=conversation_id, turn_id=turn_id, work_id=work_id)
    elif reply.startswith("Marked "):
        format_asks.forget(user_id=user_id, conversation_id=conversation_id, work_id=work_id)


@mcp.tool()
def update_reading_status(
    title: str,
    author: str,
    status: str,
    notes: str | None = None,
    date_completed: str | None = None,
    year: int | None = None,
    format: str | None = None,
) -> str:
    """Record that the reader finished a book (status 'read') or has started one (status
    'reading'). The book must already be in the catalog.

    'reading' puts the book under Reading now on their To Read list (adding it to the list
    if needed) and writes no reading history. It needs a format: pass `format` if the reader
    said it, otherwise the one already on the entry is used; when neither is known the reply
    asks you to ask the reader, and nothing is written.

    'read' logs a finished read. date_completed (ISO YYYY-MM-DD) takes precedence over year
    (a bare year is written as Jan 1 of that year — the documented convention for an unknown
    month/day, not a claim the user said "January 1"); with neither, the completion date is
    ASSUMED to be today and the reply says so — ask the user roughly when they read it if
    the exact date matters, since an assumed-today date wrongly blocks the 2-year re-read
    rule for years. Two 'read' calls with the same year (no exact date) resolve to the same
    Jan 1 date and dedup to a single row rather than logging a second read. A year-only
    entry also opens the 2-year re-read window up to ~11 months early, since it is dated
    Jan 1 regardless of which month the book was actually finished.

    Args:
        title: The book's title.
        author: The book's author.
        status: 'read' or 'reading'.
        notes: Optional reader notes, stored with a 'read'.
        date_completed: For 'read': ISO date the book was finished.
        year: For 'read': the year it was finished, when the exact date is unknown.
        format: ebook, audiobook, paperback or hardcover.
    """
    if not _valid_name(title):
        return "Error: title must be a non-empty string of at most 500 characters."
    if not _valid_name(author):
        return "Error: author must be a non-empty string of at most 500 characters."
    canonical = _normalize_status(status, _READING_STATUSES)
    if canonical is None:
        # Previously any unknown status returned success while writing NOTHING (silent
        # false-success). Reject honestly instead (SEC-002).
        return f"Error: status must be one of {', '.join(_READING_STATUSES)}; got {status!r}."
    notes = notes[:2000] if isinstance(notes, str) else None
    chosen_fmt = None
    if format is not None and str(format).strip():
        chosen_fmt = canonical_format(format)
        if chosen_fmt is None:
            return f"Error: format must be one of {FORMAT_CHOICES}; got {format!r}."

    # date resolution (GH #112): date_completed > year (Jan 1 convention) > today-fallback.
    # "Today" is the turn's, the day the Librarian was told: the reader's own when it is known.
    today = turn_context.get_today()
    assumed_today = False
    completed = today
    if canonical == "read":
        if date_completed is not None:
            try:
                completed = date.fromisoformat(str(date_completed))
            except ValueError:
                return f"Error: date_completed must be ISO YYYY-MM-DD; got {date_completed!r}."
            if completed > today:
                return f"Error: date_completed {completed.isoformat()} is in the future."
        elif year is not None:
            finished_in = _as_year(year)
            if finished_in is None or not 1900 <= finished_in <= today.year:
                return f"Error: year must be between 1900 and {today.year}; got {year!r}."
            completed = date(finished_in, 1, 1)  # convention: unknown month/day -> Jan 1 (documented)
        else:
            assumed_today = True

    user_id = get_required_user_id()  # before try: unset context must raise, not soft-fail (ADR-048)
    started: tuple[str, str | None] | None = None
    in_turn = turn_context.in_turn()
    try:
        with db_manager.get_session() as session:
            # The work is the one the title AND author name, never a work id from elsewhere
            # (ADR-073), found by the rule enrich_and_persist_work uses (GH #285). With two
            # rules, a book stored as "Title (Series, #1)" was "not found" here by its bare
            # title while enrich_and_persist_work answered with that same work's id: no call
            # could ever mark it. Several matching rows always resolve to the same one.
            work_id = two_phase.find_existing_work(session, title, author)
            work = session.get(Work, work_id) if work_id is not None else None
            if not work:
                return f"Work '{title}' by {author} not found in database."
            # The replies carry the catalog title, so the model sees which book it marked.
            stored_title = work.title
            if canonical == "reading":
                fmt, set_aside = _reader_format(chosen_fmt, (title, stored_title), user_id=user_id, work_id=work_id)
                started = _start_reading(
                    session, user_id=user_id, work_id=work_id, title=stored_title, fmt=fmt, set_aside=set_aside
                )
            elif in_turn:
                # GH #429 (owner, 30 Dec 2026; ADR-142): in a chat turn the read is logged at once, in the format
                # the reader's message names, else the one on their To Read entry, else with none. The work's one
                # stored edition is never used here: for most books the chat added it is the ebook it catalogued
                # them as, not the reader's word.
                named, _set_aside = _reader_format(chosen_fmt, (title, stored_title), user_id=user_id, work_id=work_id)
                edition_fmt = named or _entry_format(session, user_id=user_id, work_id=work_id)
            else:
                # Outside a turn (scripts), as before: the format passed, else the entry's, else the
                # work's own edition format when it is unambiguous (exactly one edition with a format).
                # With none of those nothing is guessed and nothing is written (GH #81). Scalars captured
                # before the session closes to avoid a DetachedInstanceError on the ORM object.
                entry = toread.active_entry(session, user_id=user_id, work_id=work_id)
                editions = session.query(Edition).filter(Edition.work_id == work_id).all()
                formats = [e.format for e in editions if e.format is not None]
                edition_fmt = (
                    chosen_fmt
                    or (canonical_format(entry.format) if entry is not None else None)
                    or (canonical_format(formats[0]) if len(formats) == 1 else None)
                )
                if edition_fmt is None:
                    return f"Error: nothing was logged for '{stored_title}'. {ASK_FORMAT_REPLY}"
        if started is not None:
            reply, created_fmt = started
            _note_format_ask(reply, user_id=user_id, work_id=work_id)
            # GH #304: below the `with`, so the edition is committed and no session is open.
            if created_fmt is not None:
                edition_fill.request(work_id, created_fmt, user_id=user_id)
            return reply
        logged = two_phase.add_read_event(
            work_id,
            completed=completed,
            rating=None,
            notes=notes,
            fmt=edition_fmt,
            no_format=edition_fmt is None,
            fill_format=in_turn,
        )
        if logged.get("format_added"):
            added = FORMAT_ADDED_REPLY.format(title=stored_title, date=completed.isoformat(), fmt=edition_fmt)
            return added + _not_saved(rating=None, notes=notes)
        if logged["already_logged"]:
            return f"'{stored_title}' is already logged as completed {completed.isoformat()}. No new entry written."
        note = (
            " (completion date assumed today — ask the user when they read it if it matters)" if assumed_today else ""
        )
        no_format = NO_FORMAT_NOTE if edition_fmt is None else ""
        return f"Successfully updated status for '{stored_title}' to {status}.{note}{no_format}"
    except Exception as e:
        return f"Error updating status: {str(e)}"


@mcp.tool()
def add_book_to_history(
    title: str,
    author: str,
    date_completed: str | None = None,
    rating: int | None = None,
    format: str | None = None,
    notes: str | None = None,
) -> str:
    """Add ONE book to the reading history (single-title import). Enriches + persists the
    work first if it isn't in the catalog (fast metadata in seconds; the deep trope/style
    analysis runs in the background — the return message says when that applies), then logs
    a READ EVENT. History is a log of read events: a re-read (different completion date)
    inserts a new row; the same work+date is a duplicate and is not double-logged.
    date_completed defaults to today (the Phase-4 UI will auto-fill it visibly).
    format is one of ebook, audiobook, paperback, hardcover (with none, the read takes the
    format on the reader's To Read entry, else none); any other value is refused and nothing is written."""
    if not _valid_name(title):
        return "Error: title must be a non-empty string of at most 500 characters."
    if not _valid_name(author):
        return "Error: author must be a non-empty string of at most 500 characters."
    today = turn_context.get_today()  # the day the Librarian was told, as in update_reading_status
    if date_completed is None:
        completed = today
    else:
        try:
            completed = date.fromisoformat(str(date_completed))
        except ValueError:
            return f"Error: date_completed must be ISO YYYY-MM-DD; got {date_completed!r}."
        if completed > today:
            return f"Error: date_completed {completed.isoformat()} is in the future."
    # bool is an int subclass — reject it explicitly so rating=True can't slip in as 1.
    if rating is not None and (isinstance(rating, bool) or not isinstance(rating, int) or not 1 <= rating <= 5):
        return f"Error: rating must be an integer from 1 to 5; got {rating!r}."
    given_format = format
    named = format is not None and bool(str(format).strip())
    format = canonical_format(format) if named else None
    if named and format is None:
        return f"Error: format must be one of {FORMAT_CHOICES}; got {given_format!r}. Nothing was written."
    notes = notes[:2000] if isinstance(notes, str) else None
    user_id = get_required_user_id()  # before any work: unset context must raise, not soft-fail (ADR-048)
    in_turn = turn_context.in_turn()
    # GH #429: in a chat turn a format the reader's message does not name is not theirs (the model's, or the old
    # default "ebook"), and a new book is catalogued with the catalog's default first edition rather than in it.
    lookup_format = (format if not in_turn or _reader_named_a_format((title,)) else None) or "ebook"

    resolved = None
    try:
        resolved = two_phase.enrich_fast(title, author, lookup_format)
    except Exception as e:  # noqa: BLE001 - tool surface: report, don't crash the agent loop
        return f"Error enriching '{title}': {e}"
    if resolved is None:
        return f"Error: could not resolve '{title}' by {author} — check the spelling, or the scouts found nothing."
    work_id, created = resolved
    enqueued = False
    if created:
        try:
            enqueued = enqueue_enrichment(str(work_id), user_id=_current_user_id_or_none())
        except Exception:  # noqa: BLE001 - deep pass is best-effort
            logger.exception("deep-enrichment enqueue failed for work %s", work_id)

    # GH #429 (owner, 30 Dec 2026; ADR-142): in a chat turn, the format the reader's message names, else the one on
    # their To Read entry for the book (a book started on the To Read page), else none, as for
    # `update_reading_status`. Outside a turn (the CLI, scripts) the format passed, "ebook" with none, as before.
    if not in_turn:
        fmt = format or "ebook"
    else:
        fmt = _reader_format(format, (title,), user_id=user_id, work_id=work_id)[0]
        if fmt is None:
            try:
                with db_manager.get_session() as session:
                    fmt = _entry_format(session, user_id=user_id, work_id=work_id)
            except Exception as e:  # noqa: BLE001 - tool surface: report, don't crash the agent loop
                return f"Error adding to reading history: {e}"

    try:
        logged = two_phase.add_read_event(
            work_id,
            completed=completed,
            rating=rating,
            notes=notes,
            fmt=fmt,
            no_format=fmt is None,
            fill_format=in_turn,
        )
    except Exception as e:  # noqa: BLE001
        return f"Error adding to reading history: {e}"
    # The replies carry the catalog title, as update_reading_status's do (PR #306 review): the
    # work may be stored under a series label the request did not give, and the model should
    # see which book the read is on.
    stored = logged.get("title")
    shown = stored if isinstance(stored, str) and stored.strip() else title
    if logged.get("format_added"):
        return FORMAT_ADDED_REPLY.format(title=shown, date=completed.isoformat(), fmt=fmt) + _not_saved(
            rating=rating, notes=notes
        )
    if logged["already_logged"]:
        return f"'{shown}' is already logged as completed {completed.isoformat()}. No new entry written."
    msg = f"Added '{shown}' to your reading history (work {work_id}, read #{logged['read_number']})."
    if created and enqueued:
        msg += (
            " I'm still analyzing this book in the background (~1-2 minutes) — its tropes and"
            " styles will be ready on your next turn, so tell the user that and don't draw"
            " trope-based conclusions about it yet."
        )
    if fmt is None:
        msg += NO_FORMAT_NOTE
    return msg


# GH #128: the justification is shown alone on one book's card, so it must be about that one
# book. Room for two full sentences with trope evidence; a reply pitching several titles runs
# well past it. A bound cannot prove a text is about one book — the tool description and the
# Librarian prompts carry that — it only keeps the known failure (the whole reply) out of the row.
MAX_JUSTIFICATION_CHARS = 500


def check_justification(justification: str | None, tool: str = "log_suggestion") -> tuple[str | None, str | None]:
    """Applies the one-book justification contract to model-supplied text.

    Args:
        justification: The rationale the model supplied for one book.
        tool: The tool the model should call again with a shorter one.

    Returns:
        (text to store, problem). Over-long text stores nothing rather than a truncated
        prefix: the head of a multi-book reply is still the wrong text for this book.
    """
    text = (justification or "").strip()
    if not text:
        return None, None
    if len(text) > MAX_JUSTIFICATION_CHARS:
        return None, (
            f"justification was NOT stored: {len(text)} characters exceeds the {MAX_JUSTIFICATION_CHARS} limit."
            " It must be one or two sentences about this book only — not your reply, and no other"
            f" recommended titles. Call {tool} again for this work_id with a short one."
        )
    return text, None


@mcp.tool()
def log_suggestion(work_id: str, context: str, justification: str, conversation_id: str | None = None) -> str:
    """Records ONE recommended book as a pitch (one-shot pipelines only; the chat Librarian
    uses present_recommendations). Call it once per recommended book: three recommendations
    means three calls, each with that book's own work_id and justification. It does not put
    the book on the reader's To Read list.

    The justification is shown to the user on that book's card if they save it, on its own,
    away from the chat. Write one or two sentences on why THIS book fits this reader, about this book only.
    Never paste your reply or a specialist's full answer, and never name or pitch the other
    recommended titles in it.

    Args:
        work_id: Catalog id (UUID) of the single book being recommended.
        context: A few words on what prompted the pick (e.g. the request or mood).
        justification: One or two sentences, at most 500 characters, about this book only.
            Longer text is not stored.
        conversation_id: Optional id of the conversation the pick came from.
    """
    uuid_obj = _parse_uuid(work_id)
    if uuid_obj is None:
        return f"Error: work_id must be a valid UUID, got {work_id!r}."
    rationale, problem = check_justification(justification)
    user_id = get_required_user_id()  # before try: unset context must raise, not soft-fail (ADR-048)
    try:
        with db_manager.get_session() as session:
            # SEC-002 referent check: a suggestion must point at a real catalog work.
            if session.get(Work, uuid_obj) is None:
                return f"Error: no work exists with id {work_id}."
            # GH #95 (closes #88's root cause): dedup on the active-suggestion partial
            # unique (user_id, work_id) WHERE status='Suggested' — get_or_create backstops
            # the same race the old unconditional INSERT was vulnerable to.
            suggestion, created = get_or_create(
                session,
                Suggestions,
                work_id=uuid_obj,
                user_id=user_id,
                status="Suggested",
                defaults={
                    "context": (context or "")[:200],
                    "justification": rationale,
                    "conversation_id": _parse_uuid(conversation_id),
                },
            )
            if not created:
                # A re-pitch restarts the cooldown (#163); without this a book whose pitch
                # is older than the window would be offered on every later run.
                suggestion.suggested_at = datetime.now(UTC)
                # The retry path after a refused justification, and picks logged without one
                # (imports). An existing rationale is never overwritten.
                reply = f"Already an active suggestion for work {work_id} — not duplicated."
                if (suggestion.justification or "").strip():
                    return reply  # nothing to fix, so no retry request even if this text was refused
                if rationale:
                    suggestion.justification = rationale
                    return f"Already an active suggestion for work {work_id} — not duplicated; justification added."
            else:
                reply = f"Logged suggestion for work {work_id}."
            return f"{reply} But the {problem}" if problem else reply
    except Exception as e:
        return f"Error logging suggestion: {str(e)}"


MAX_PICKS_PER_CALL = 10
PRESENT_LOCK_NAMESPACE = pitches.PRESENT_LOCK_NAMESPACE

_PRESENT_MISMATCH_HELP = (
    "Nothing was recorded for this pick. Present the work you are actually recommending: enrich it with"
    " enrich_and_persist_work (title and author) to get its id, then present that id. Only if the book you"
    " mean really is the one this work_id names, call again with that title and call it that in your reply."
)
_SAVE_MISMATCH_HELP = (
    "Nothing was saved. Save the book the reader asked for: find its work_id (the APP NOTE, recall_pitches, or"
    " enrich_and_persist_work for a book that is not in the catalog yet) and call again with that id and its"
    " title. Do not save this one unless the reader asked for it."
)


_STATUS_MISMATCH_HELP = (
    "Act on the book the reader was talking about: find its work_id (the APP NOTE or recall_pitches) and call"
    " again with that id and its title. If that book was never pitched or saved, there is nothing to change."
)


def _next_turn_position(
    session, user_id: UUID, turn_id: UUID | None, pending: Mapping[UUID, int | None] | None = None
) -> int | None:
    """The position the next pitch of this turn takes under the reply; None with no turn.
    Callers hold the reader's presenting lock, or two calls would read the same answer.

    `pending` is the turn's `turn_context.pending_moves()`: a book pitched again has its
    place under the reply to come, but its row still sits under the earlier reply (GH #293),
    so the stored rows alone would hand its position out twice."""
    if turn_id is None:
        return None
    last = session.execute(
        select(func.max(Suggestions.turn_position)).where(
            Suggestions.user_id == user_id, Suggestions.turn_id == turn_id
        )
    ).scalar()
    taken = [last, *(pending or {}).values()]
    return max((position for position in taken if position is not None), default=-1) + 1


@contextmanager
def _notes_dropped_on_error(pending: dict[UUID, int | None] | None, noted: list[UUID]) -> Iterator[None]:
    """Take a presenting call's own pending-move notes back if its body fails, BEFORE the
    session around it ends (enter this after the session, so it exits first).

    The session's rollback releases the reader's presenting lock. A parallel call of the
    same turn that was waiting for the lock must not find a note this call is about to
    drop: it would not note the book itself, and the move would be lost (PR #297 review).
    `noted` is emptied, so the caller's own handler cannot drop a note that the parallel
    call has made since.
    """
    try:
        yield
    except Exception:
        if pending is not None:
            for pitch_id in noted:
                pending.pop(pitch_id, None)
        noted.clear()
        raise


_REFUSALS = {
    "invalid_work_id": "work_id must be a catalog id (UUID) exactly as a tool returned it.",
    "unknown_work": "No catalog book has this id. Use 'enrich_and_persist_work' for a discovery first.",
    # GH #392: reader_asked lifts a Not for me only when the reader's latest message writes the
    # title, so this must not offer the retry for a book that was only described.
    "dismissed": (
        "The reader marked this book Not for me. Do not recommend it. Only if the message the reader just sent"
        " writes this book's title and asks for it, call again with reader_asked=true."
    ),
    "cooldown": (
        "You pitched this book to this reader recently. Recommend a different book. Only if the reader named or"
        " described this book in this conversation, call again with reader_asked=true."
    ),
    "already_read": (
        "The reader finished this book less than 2 years ago. Recommend a different book. Only if the reader"
        " wrote this book's title in this conversation and asked for it, call again with reader_asked=true."
    ),
    "too_many": f"At most {MAX_PICKS_PER_CALL} books per call.",
    "missing_title": (
        "Each pick needs 'title': the title you are using for this book in your reply. Nothing was recorded for"
        " this pick. Call again with it."
    ),
}

# GH #282: reader_asked was set on books the reader had not asked for (a series named, a volume
# already read presented), so for a recent read the tool checks the reader's own words.
_UNNAMED_READ = (
    "The reader finished this book less than 2 years ago, and they have not written its title in this"
    " conversation, so reader_asked does not apply. Nothing was recorded for this pick: leave it out of your"
    " reply. If you think they want it again, tell them it is one they finished recently and that they can"
    " name it to see it again."
)

# The titles in a refusal are catalog text (web-derived) and model text: one line, bounded.
_MAX_ECHO_CHARS = 120


def _echo(text) -> str:
    return " ".join(str(text or "").split())[:_MAX_ECHO_CHARS]


def _unnamed_dismissal(title: str) -> str:
    """The refusal of a Not for me book sent with reader_asked whose title the message the reader
    just sent does not write (GH #392). The model set the flag on books nobody named, and lifting
    the hold took the reader's verdict back in the database; a reader who described the book is
    asked.

    The question it suggests must make the reader WRITE the title: a yes to a question that only
    the Librarian's message names would be refused again, since the Librarian's own words never
    count. The card's Undo (`POST /api/pitches/{id}/undismiss`) is named only where the APP NOTE
    shows the book as marked Not for me, i.e. where its card is in this conversation."""
    return (
        "The reader marked this book Not for me, and the message they just sent does not write its title,"
        " so reader_asked does not apply and their Not for me stands. Nothing was recorded for this pick:"
        " leave it out of your reply and do not show it unless their next message writes its title. If they"
        f" seem to want it, ask them to write it, for example: \"You marked '{_echo(title)}' Not for me before."
        ' If you want it anyway, tell me its title." A yes alone does not lift it, and neither does a title'
        " they wrote earlier. If the APP NOTE lists this book as marked Not for me, you may also tell them they"
        " can tap Undo beside Not for me on its card."
    )


def _unnamed_read(*, dismissed: bool) -> str:
    """`_UNNAMED_READ`, and, for a recent read the reader also marked Not for me, that too: the
    refusal stays "already_read", and the Librarian must not offer the book back as a re-read."""
    if not dismissed:
        return _UNNAMED_READ
    return (
        f"{_UNNAMED_READ} They also marked it Not for me, so do not offer it to them again unless their next"
        " message writes its title; that lifts both."
    )


def _names_pick(
    session,
    texts: Sequence[str],
    work_id: UUID,
    title: str,
    siblings: Sequence[str],
    in_series: Sequence[str],
    held_by: series_place.SeriesPlace | None,
) -> bool:
    """Whether `texts` name the pick for reader_asked: its title (`names_title`) or, for a book
    held as a later volume, its series and number (`names_volume`, ADR-128). The series names
    are read only when the title was not written."""
    if names_title(texts, title, siblings, in_series):
        return True
    return held_by is not None and names_volume(texts, *_series_volumes(session, work_id))


def _dismissal_texts() -> list[str]:
    """The reader's messages that may name a Not for me book for reader_asked (GH #392): only the
    message they just sent (the owner, 29 Dec 2026: "only the latest message"), from the turn
    context, with or without a stored conversation. A title typed earlier, even while turning
    the book down, never lifts it. With no message in the context, nothing names the book.
    The same window decides whether the reader spoke of the format of a start (`_reader_format`)."""
    current = turn_context.get_reader_message()
    return [current] if current else []


_RIVAL_POOL = 50  # catalog titles looked at when a title matched only by its part before a colon


def _like_prefix(text: str) -> str:
    escaped = text.lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"{escaped}%"


def _rival_work(session, work_id, given: str) -> tuple[UUID, str] | None:
    """Another catalog work that `given` names more exactly than it names `work_id`.

    Called only when the title matched by a colon cut ("Dune" for "Dune: House Atreides",
    or "Red Rising: Golden Son" for "Red Rising"). Such a title is a short form of one book
    and may be the whole title of another volume. Best effort: it looks at catalog titles
    that start the way the given title does, so a rival spelled with a different leading
    article is missed, and a rival that is not in the catalog cannot be seen at all.
    """
    head = given.split(":")[0].strip()
    if not head:
        return None
    rows = session.execute(
        select(Work.id, Work.title)
        .where(Work.id != work_id, func.lower(Work.title).like(_like_prefix(head), escape="\\"))
        .order_by(func.length(Work.title), Work.id)
        .limit(_RIVAL_POOL)
    )
    for other_id, other_title in rows:
        if match_strength(given, other_title) == DIRECT:
            return other_id, other_title
    return None


def title_problem(work_id, given, catalog: str, session=None) -> tuple[str, str] | None:
    """The title check every tool applies before it acts on a work id for the reader
    (ADR-073): the model says which book it means, and the id must be that book.

    Args:
        work_id: The id the model sent.
        given: The title the model sent for it.
        catalog: The title of the work with that id.
        session: When given, a title that matched only by its part before a colon is also
            refused if the catalog holds another work it names exactly (`_rival_work`).

    Returns:
        None when the title names the work; else (reason, what is wrong), with reason
        "missing_title" or "title_mismatch". The caller adds what to do next.
    """
    if not isinstance(given, str) or not given.strip():
        return "missing_title", "no title was given for this work_id"
    strength = match_strength(given, catalog)
    what = f"work_id {work_id} is '{_echo(catalog)}', but you called it '{_echo(given)}'"
    if strength == NO_MATCH:
        return "title_mismatch", what
    if strength != DIRECT and session is not None:
        rival = _rival_work(session, work_id, given)
        if rival is not None:
            return (
                "title_mismatch",
                f"{what}, and '{_echo(rival[1])}' is a different book in the catalog (work_id {rival[0]})",
            )
    return None


class RecommendationPick(BaseModel):
    """One book the Librarian is presenting in its reply."""

    work_id: str = Field(description="Catalog id (UUID) of the book, exactly as a tool returned it.")
    title: str = Field(
        description=(
            "The title you are using for this book in your reply. It must be the title of the book with this"
            " work_id: a pick whose title names a different book (another volume of the series, for example)"
            " is refused."
        )
    )
    justification: str = Field(
        description=(
            f"One or two sentences, at most {MAX_JUSTIFICATION_CHARS} characters, on why THIS book fits this"
            " reader. About this book only: never your reply, never the other recommended titles."
        )
    )
    reader_asked: bool = Field(
        default=False,
        description=(
            "true ONLY when the reader named or described this book in this conversation and asked for it."
            " Naming a series, an author or a genre is not naming the book, and asking what to read next in a"
            " series never asks for a volume already read. It overrides the hold on recently pitched, recently"
            " read and Not for me books; for a book the reader finished less than 2 years ago it works only when"
            " the reader wrote the book's title in this conversation."
        ),
    )
    # Plain list / str with empty defaults, not `| None`: the declaration Gemini is given
    # then carries a plain array and a plain string instead of an anyOf with null.
    because_tropes: list[str] = Field(
        default_factory=list,
        description=(
            f"Optional. Up to {pitches.MAX_BECAUSE_TROPES} tropes of THIS book that drove the match, spelled"
            " exactly as a tool returned them for this book. Shown highlighted on the book's card. Names that"
            " are not tropes of this book are dropped. Leave empty rather than guess."
        ),
    )
    because_title: str = Field(
        default="",
        description=(
            "Optional. The exact title of ONE book from the reader's history or their To Read list that this"
            " pick echoes. Shown on the book's card. A title that is in neither is dropped. Leave empty"
            " rather than guess."
        ),
    )


_latest_completions = pitches.latest_completions


def _reader_messages_select(user_id: UUID, conversation_id: UUID) -> Select:
    """The newest stored messages of one of the reader's own conversations, as many as the
    model is seeded with (`transcript.seed_limit`), newest first, with their role."""
    return (
        select(Message.role, Message.content)
        .join(Conversation, Conversation.id == Message.conversation_id)
        .where(Message.conversation_id == conversation_id, Conversation.user_id == user_id)
        .order_by(Message.created_at.desc(), Message.id.desc())
        .limit(transcript.seed_limit())
    )


def _reader_texts(session, user_id: UUID, conversation_id: UUID | None) -> list[str]:
    """What the reader wrote in this conversation: the running turn's message, which is
    stored only after the reply (chat/turn.py), then the stored ones; one query. With no
    conversation (the CLI, the Claude backend) only the turn's message, if any, is known."""
    current = turn_context.get_reader_message()
    texts = [current] if current else []
    if conversation_id is not None:
        rows = session.execute(_reader_messages_select(user_id, conversation_id)).all()
        texts.extend(content for role, content in rows if role == "user")
    return texts


_SIBLING_POOL = 500  # other works by the pick's authors looked at; more than any author has


def _sibling_titles_select(work_id: UUID) -> Select:
    """Titles of the other catalog works that share an author with `work_id`."""
    by_pick = aliased(WorkContributor)
    return (
        select(Work.title)
        .distinct()
        .join(WorkContributor, WorkContributor.work_id == Work.id)
        .where(
            Work.id != work_id,
            WorkContributor.role == "Author",
            WorkContributor.author_id.in_(
                select(by_pick.author_id).where(by_pick.work_id == work_id, by_pick.role == "Author")
            ),
        )
        .limit(_SIBLING_POOL)
    )


def _sibling_titles(session, work_id: UUID) -> list[str]:
    """`_sibling_titles_select`, run: what `names_title` needs to tell "Dune" from "Dune
    Messiah" and a series name before a colon from a title."""
    return list(session.execute(_sibling_titles_select(work_id)).scalars())


def _series_volumes_select(work_id: UUID) -> Select:
    """The series of every book by the authors of `work_id`: their folded names, the book's place, and whether
    the book is `work_id` itself."""
    by_pick, theirs = aliased(WorkContributor), aliased(WorkContributor)
    by_its_authors = (
        select(theirs.work_id)
        .join(by_pick, by_pick.author_id == theirs.author_id)
        .where(by_pick.work_id == work_id, by_pick.role == "Author", theirs.role == "Author")
    )
    return (
        select(
            Series.match_key,
            Series.alias_keys,
            WorkSeries.position,
            WorkSeries.position_end,
            (WorkSeries.work_id == work_id).label("own"),
        )
        .join(WorkSeries, WorkSeries.series_id == Series.id)
        .where(
            or_(WorkSeries.work_id == work_id, WorkSeries.work_id.in_(by_its_authors)),
            Series.not_a_series_at.is_(None),
        )
    )


def _series_volumes(session, work_id: UUID) -> tuple[list[SeriesVolume], set[str]]:
    """`_series_volumes_select`, run: the volumes `work_id` is, by the series it is in, and the names of all its
    authors' series, which `names_volume` needs to tell "Mistborn" from "Mistborn Era 2". A book that holds several
    volumes, or stands between two, is no volume a reader can ask for by a number."""
    volumes, known = [], set()
    for match_key, alias_keys, position, position_end, own in session.execute(_series_volumes_select(work_id)):
        names = (match_key, *alias_keys)
        known.update(names)
        if own and position is not None and position_end is None and position == int(position):
            volumes.append(SeriesVolume(names, int(position)))
    return volumes, known


def _coerce_pick(raw) -> tuple[str, str, str, bool, object, object]:
    """(work_id, title, justification, reader_asked, because_tropes, because_title) from a model
    instance (ADK converts the tool arguments) or a plain dict (the Claude backend passes
    JSON through). Anything else is an empty pick, refused as an invalid id. The two
    because-values are passed on as sent, whatever their type: pitches.validate_because
    drops what is malformed, and a pick is never refused over them."""
    if isinstance(raw, BaseModel):
        raw = raw.model_dump()
    if not isinstance(raw, dict):
        return "", "", "", False, None, None
    justification = raw.get("justification")
    title = raw.get("title")
    return (
        str(raw.get("work_id") or ""),
        title if isinstance(title, str) else "",
        justification if isinstance(justification, str) else "",
        raw.get("reader_asked") is True,
        raw.get("because_tropes"),
        raw.get("because_title"),
    )


@mcp.tool()
def present_recommendations(picks: list[RecommendationPick]) -> dict:
    """Present books to the reader. Call it in the same turn as your reply, with every book
    you recommend in that reply, in the order you mention them. It records each pitch and
    puts a Save / Not for me row for each book under your reply. A book you did not present
    gets no row. It does NOT put anything on the reader's To Read list.

    The book you present must be the book you name. Each pick carries the title you are
    using for the book in your reply, and it is checked against the catalog title of its
    work_id. A pick whose title names a different book, such as another volume of the same
    series, is refused with "title_mismatch" and nothing is recorded for it. To recommend a
    different volume than the candidate you were given, get that volume's own id with
    enrich_and_persist_work and present that.

    Returns {"presented": [{work_id, title, authors, state, because_tropes, because_title,
    re_read, finished_on, note?}], "refused": [{work_id, reason, message}]}. title and
    authors are the CATALOG title and authors of the book that was recorded: that is the
    book the reader gets a row for, so name that book in your reply. state is what the
    reader has done with the book: "none", "saved", "reading", "finished" or "dismissed". A
    "note" means that book's justification was not stored: call again for that work_id with
    a shorter one.

    re_read is true when the reader has finished that book before, by their history;
    finished_on is the date they last finished it (null when never). The book's row shows it
    as a re-read with that year, so say in your reply that it is a re-read.

    because_tropes and because_title in the result are what was KEPT of the ones you sent:
    a trope that is not on the book, or a title that is not in the reader's history, is
    dropped (the book is still presented). Do not tell the reader a reason that was dropped.

    A refused book gets no row, so do not recommend it in your reply. Reasons: "cooldown"
    (you pitched it to this reader recently), "dismissed" (the reader marked it Not for me),
    "already_read" (the reader finished it less than 2 years ago), "unknown_work" /
    "invalid_work_id" (not a catalog id), "title_mismatch" (the title is not this
    work_id's title), "missing_title", "too_many". The other books in the same call
    are still presented. For "already_read", reader_asked lifts the refusal only when the
    reader wrote the book's title in this conversation; when they did not, the message says
    so.

    Args:
        picks: The books, at most 10. Each has work_id, title, justification, reader_asked
            (true only when the reader named or described that book in this conversation),
            and optionally because_tropes (up to 3 tropes of that book that drove the match)
            and because_title (one book from the reader's history or To Read list that it echoes).
    """
    return _present(picks, series_order=False)


# Added to the presenting tool's own description, which stays as it is, with CHAT_SERIES_ORDER on
# (GH #300, ADR-118). Like the genre search's variants, this one is not registered with FastMCP.
_LATER_VOLUME_DOC = """

"later_volume" is one more reason: in a series that is read in order, the book is further on
than the reader's next volume. The message names the series and that next volume, with its
work_id when it is known, and says what to do instead. reader_asked lifts this refusal only
when the reader asked for the book in this conversation by its title, or by the series and its
number together: "book 3 of" a series names a book. The rule is on the books you present:
your reply and a justification may mention a later volume."""


@_offered_as(present_recommendations, inspect.getdoc(present_recommendations) + _LATER_VOLUME_DOC)
def present_recommendations_in_order(picks: list[RecommendationPick]) -> dict:
    return _present(picks, series_order=True)


def _number(value) -> str:
    """A position as a reader writes it: "3", "2.5", "10"."""
    return f"{value.normalize():f}"


# A hint, not a list to work through: the last few the reader finished are the likeliest.
_MAX_FINISHED_NAMED = 3


def _later_volume_message(
    place: series_place.SeriesPlace, *, asked: bool, finished: Sequence[str] = (), listed: bool = False
) -> str:
    """Why a pick is refused as "later_volume", and what to do instead.

    A small model reads it, once for each refused book, so each thing is said once and briefly:
    - what is wrong, and that it is not the kind of book: the model has left that out of its next search;
    - that the other books stand: it has sent a whole new set beside them;
    - a way on that does not need the next volume, which another rule may hold back or a look-up may not find.
      Otherwise the model could go on presenting volumes;
    - what lifts it, which is what `_present` checks.
    It says no more than is known. The reader's place is what their LINKED reads show, and a place with no book is
    not a book we lack.

    Args:
        place: The series that refuses the pick, and the pick's place in it.
        asked: Whether the pick came with reader_asked, without the reader having asked for that book.
        finished: Books the reader has finished that may be the next volume. The model is then not sent to
            that volume. The volume after it is the right one to talk about, and the reader asking for it is
            what brings it up: a guess of ours never lifts the refusal.
        listed: Whether the next volume is on the reader's To Read list, saved or being read. It is then theirs
            already, and presenting it as a find would be wrong, unless they asked what comes next in the series.
    """
    at = _number(place.position)
    at = f"volume {at}" if place.position_end is None else f"volumes {at}-{_number(place.position_end)}"
    following = place.next
    further = " If the reader says they have read further, offer to log those books first."
    if finished:
        titles = ", ".join(f"'{_echo(title)}'" for title in finished[:_MAX_FINISHED_NAMED])
        known = f"volume {following.number}. That may be a book they have finished: {titles}"
        instead = (
            f"a different book. If they have read volume {following.number}, do not present it: say which volume comes"
            " after it, and that they can see that one by writing its title."
        )
        further = ""
    elif following.work_id is None:
        known = f"volume {following.number}, for which no book is linked here"
        instead = "that volume, with its id from enrich_and_persist_work, or a different book."
    else:
        known = f"volume {following.number}, '{_echo(following.title)}' (work_id {following.work_id})"
        instead = "that volume or a different book."
        if following.held_back:
            known += ", which is held back too, being further on in another of its series"
            instead = "a different book."
        elif listed:
            known += ", which is on their To Read list already"
            instead = (
                "that volume if the reader asked what comes next in this series. If not, a different book, and remind"
                " them of that volume in your reply."
            )
    # A set of volumes has no number of its own, so only its title lifts this.
    numbered = place.position_end is None
    if asked:
        missing = "this book's title, or its series and number," if numbered else "this book's title"
        lifted = (
            f"reader_asked does not apply: we did not find {missing} in the reader's messages. If they want this very"
            " book, tell them to write its title."
        )
    else:
        by = "title, or by series and number" if numbered else "title"
        lifted = f"Only if the reader asked for this book by {by}, send it again with reader_asked=true."
    return (
        f"Not shown: {at} of '{_echo(place.series)}', which is read in order. By the reads we know of, the reader's"
        f" next is {known}. Only the volume is wrong, not the kind of book: add no new exclusion to your searches"
        " because of it, and keep those the reader asked for. Any books already presented stand. Present only a"
        f" replacement: {instead}{further} {lifted}"
    )


def _present(picks: list[RecommendationPick], *, series_order: bool) -> dict:
    """The body of the presenting tool, in both of its variants.

    Args:
        picks: The books, as the model sent them.
        series_order: Whether a book past the reader's next volume is refused (`later_volume`). It costs
            one more statement a call. When picks are refused, also the reader's To Read list (a book is linked
            to a next volume) and their finished books (none is linked to one). A book sent
            with reader_asked costs the conversation and its sibling titles, as "already_read" does, and the
            names of its authors' series when the reader did not write its title.

    reader_asked lifts a hold only when the reader's words name the book (`names_title`; for a later volume
    also `names_volume`) for a recent read, a later volume and a Not for me (GH #392); a cooldown alone is
    lifted by the flag. The older two read the conversation (`_reader_texts`); a Not for me only the message
    the reader just sent (`_dismissal_texts`). Every pick sent with it reads, and locks, its latest pitch row.
    """
    user_id = get_required_user_id()  # before try: unset context must raise, not soft-fail (ADR-048)
    conversation_id, turn_id = turn_context.get_turn()
    # GH #293: a book pitched again keeps its row under the reply that shows it until this
    # turn's reply is stored. The turn is told the move it owes; nothing is moved here.
    pending = turn_context.pending_moves() if turn_id is not None else None
    if turn_id is not None and pending is None:
        # A chat backend must run tools in a context that shares the turn's note (rule 4 in
        # chat/backend.py). Without it nothing can move a card, and nothing else would say so.
        logger.warning(
            "present_recommendations: turn %s has no pending-move note in this context;"
            " a book pitched again will stay under the earlier reply",
            turn_id,
        )
    noted: list[UUID] = []
    if isinstance(picks, (dict, BaseModel)):
        picks = [picks]  # one book sent bare instead of in a list
    if not isinstance(picks, list):
        # Say so: an empty success would leave the model recommending in prose with no rows.
        return {
            "presented": [],
            "refused": [],
            "error": "Nothing was presented: picks must be a list of {work_id, title, justification} objects.",
        }
    coerced = [_coerce_pick(p) for p in picks]
    presented: list[dict] = []
    refused: list[dict] = []

    def _refuse(work_id: str, reason: str, message: str | None = None) -> None:
        refused.append({"work_id": work_id, "reason": reason, "message": message or _REFUSALS[reason]})

    try:
        with db_manager.get_session() as session, _notes_dropped_on_error(pending, noted):
            # One presenting call per reader at a time. The model may issue several calls in
            # one turn in parallel (each would read the same "next position"), and two tabs
            # presenting overlapping books in opposite orders could otherwise deadlock on
            # each other's pitch rows.
            advisory_xact_lock(session, PRESENT_LOCK_NAMESPACE, str(user_id))
            now = datetime.now(UTC)
            position = _next_turn_position(session, user_id, turn_id, pending)
            parsed = [_parse_uuid(raw_id) for raw_id, *_rest in coerced[:MAX_PICKS_PER_CALL]]
            candidate_ids = [wid for wid in parsed if wid is not None]
            too_far: dict[UUID, series_place.SeriesPlace] = {}
            unplaced: Mapping[UUID, Sequence[str]] = {}
            if series_order:
                places = series_place.read_places(session, user_id=user_id, work_ids=candidate_ids)
                refusing = {wid: series_place.refusing(its_places) for wid, its_places in places.items()}
                too_far = {wid: place for wid, place in refusing.items() if place is not None}
                unplaced = series_place.unplaced_reads(
                    session,
                    user_id=user_id,
                    work_ids=[wid for wid, place in too_far.items() if place.next.work_id is None],
                )
            # The next volumes a refusal would name ride along: one of them may be finished in another
            # copy, which the series links do not show.
            next_ids = [place.next.work_id for place in too_far.values() if place.next.work_id is not None]
            last_read = _latest_completions(session, user_id, [*candidate_ids, *next_ids])
            on_list = toread.active_work_ids(session, user_id=user_id) if next_ids else set()
            reader_texts: list[str] | None = None  # read once, only if a pick needs it
            seen: set[UUID] = set()
            for index, (raw_id, given, justification, reader_asked, raw_tropes, raw_title) in enumerate(coerced):
                if index >= MAX_PICKS_PER_CALL:
                    _refuse(raw_id, "too_many")
                    continue
                work_id = _parse_uuid(raw_id)
                if work_id is None:
                    _refuse(raw_id, "invalid_work_id")
                    continue
                # SEC-002 referent check: a pitch must point at a real catalog work.
                title = session.execute(select(Work.title).where(Work.id == work_id)).scalar_one_or_none()
                if title is None:
                    _refuse(raw_id, "unknown_work", _handed_hint(session, given))
                    continue
                # Before anything is written, reader_asked's dismissal-clearing included, and
                # before the duplicate skip: the same id sent again under another book's name
                # must be refused, not dropped without a word.
                mismatch = title_problem(work_id, given, title, session)
                if mismatch is not None:
                    reason, what = mismatch
                    _refuse(raw_id, reason, None if reason == "missing_title" else f"{what}. {_PRESENT_MISMATCH_HELP}")
                    continue
                if work_id in seen:
                    continue  # the same book twice in one call is one row
                # The candidate-search rule (reread_eligibility), applied here too because
                # the model can present ids from anywhere. Unlike block_reason's holds, a
                # To Read entry does not lift it: the book is still one they just read.
                recently_read = work_id in last_read and not reread_eligibility(last_read[work_id])[0]
                # GH #300, by the same reasoning, list entry included. Never for a book they have
                # finished: a copy without a series link can hide that read from the series.
                held_by = None if work_id in last_read else too_far.get(work_id)
                finished = unplaced.get(work_id, ())
                if held_by is not None and held_by.next.work_id in last_read:
                    finished = [held_by.next.title]
                listed = held_by is not None and held_by.next.work_id in on_list
                # GH #392: a Not for me is the reader's own verdict, so the flag alone does not lift
                # it. Read with the latest pitch row locked and held to the clear below: a Not for me
                # given after this read waits for this call instead of being taken back unjudged.
                dismissed = reader_asked and pitches.dismissal_holds(
                    session, user_id=user_id, work_id=work_id, lock=True
                )
                if reader_asked and (recently_read or held_by is not None or dismissed):
                    if reader_texts is None:
                        reader_texts = _reader_texts(session, user_id, conversation_id)
                    # Only the part of a title in front of a colon can be the name of a series.
                    in_series = series_names(session, work_id) if ":" in title or "\uff1a" in title else ()
                    siblings = _sibling_titles(session, work_id)
                    named = _names_pick(session, reader_texts, work_id, title, siblings, in_series, held_by)
                    # The older holds read the conversation; a Not for me only the latest message.
                    named_for_dismissal = dismissed and _names_pick(
                        session, _dismissal_texts(), work_id, title, siblings, in_series, held_by
                    )
                    if not named:
                        # One refusal. The other holds come first: each tells the model what the reader
                        # would have to write, and that lifts a Not for me on the book too.
                        if held_by is not None:
                            message = _later_volume_message(held_by, asked=True, finished=finished, listed=listed)
                            _refuse(raw_id, "later_volume", message)
                        elif recently_read:
                            _refuse(raw_id, "already_read", _unnamed_read(dismissed=dismissed))
                        else:
                            _refuse(raw_id, "dismissed", _unnamed_dismissal(title))
                        continue
                    if dismissed and not named_for_dismissal:
                        _refuse(raw_id, "dismissed", _unnamed_dismissal(title))
                        continue
                if reader_asked:
                    pitches.clear_dismissal(session, user_id=user_id, work_id=work_id, now=now)
                else:
                    reason = pitches.block_reason(
                        session,
                        user_id=user_id,
                        work_id=work_id,
                        turn_id=turn_id,
                        repitched=pending or (),
                        now=now,
                    )
                    if reason is None and recently_read:
                        reason = "already_read"
                    if reason is not None:
                        _refuse(raw_id, reason)
                        continue
                    if held_by is not None:
                        message = _later_volume_message(held_by, asked=False, finished=finished, listed=listed)
                        _refuse(raw_id, "later_volume", message)
                        continue
                seen.add(work_id)
                rationale, problem = check_justification(justification, tool="present_recommendations")
                because_tropes, because_title = pitches.validate_because(
                    session,
                    user_id=user_id,
                    work_id=work_id,
                    because_tropes=raw_tropes,
                    because_title=raw_title,
                )
                pitch, _created = pitches.record_pitch(
                    session,
                    user_id=user_id,
                    work_id=work_id,
                    justification=rationale,
                    conversation_id=conversation_id,
                    turn_id=turn_id,
                    turn_position=position,
                    now=now,
                    because_tropes=because_tropes,
                    because_title=because_title,
                    because_supplied=pitches.supplies_because(raw_tropes, raw_title),
                    repitched=pending or (),
                )
                shown_at = pitch.turn_position
                if pending is not None and pitch.turn_id != turn_id:
                    # Noted while the reader's presenting lock is held, so a parallel call
                    # of this turn sees it. A second pitch in the turn keeps the first place.
                    if pitch.id not in pending:
                        pending[pitch.id] = position
                        noted.append(pitch.id)
                    shown_at = pending[pitch.id]
                if position is not None and shown_at == position:
                    position += 1
                # Only the latest finish is at hand. The pitch is made today, so it is the one on
                # or before the pitch; this row is read for authors and state only, and the
                # result's finished_on comes from last_read below.
                row = pitches.rec_item(session, pitch, history={w: [d] for w, d in last_read.items()})
                finished_on = last_read.get(work_id)
                item = {
                    "work_id": str(work_id),
                    # the catalog's title and authors: what the reader's row will say
                    "title": title,
                    "authors": row["authors"],
                    "state": row["state"],
                    # what the row holds, so the Librarian never claims a dropped reason
                    "because_tropes": list(pitch.because_tropes or []),
                    "because_title": pitch.because_title,
                    # stated from the reader's history, so the reply can say so (GH #282)
                    "re_read": finished_on is not None,
                    "finished_on": finished_on.isoformat() if finished_on is not None else None,
                }
                if problem:
                    item["note"] = problem
                presented.append(item)
        return {"presented": presented, "refused": refused}
    except Exception as e:  # noqa: BLE001 - tool surface: report, don't crash the agent loop
        logger.exception("present_recommendations failed")
        if pending is not None:
            # Only a failed COMMIT gets here with notes left (a failed body dropped them
            # under the lock, above). The pitches were rolled back, so the turn owes no move
            # for them. RESIDUAL: the lock is already released, so a parallel call of this
            # turn that pitched the same book in between relied on a note dropped here.
            for pitch_id in noted:
                pending.pop(pitch_id, None)
        return {"presented": [], "refused": refused, "error": f"Nothing was presented: {e}"}


@mcp.tool()
def save_to_read(
    work_id: str,
    title: str,
    justification: str = "",
    because_tropes: list[str] = None,
    because_title: str = "",
) -> str:
    """Put a book on the reader's To Read list. Call it only when the reader explicitly asks
    you to save or add the book ("save the second one", "add that to my list"); never because
    you recommended it. Save exactly the book the reader asked for: one call per book.

    The title is checked against the catalog title of work_id. If it names a different book
    (another volume of the series, for example) NOTHING is saved and the reply says which
    book that work_id is: find the right id and call again.

    The reply names the catalog title of the book that was saved, or says it was already on
    the list. Tell the reader that title.

    Pass a justification: the reader's card for this book shows it. If you have not
    presented this book before, the save also puts its row under your reply, shown as on
    their list. A reason already stored for the book is kept, not replaced.

    Args:
        work_id: Catalog id (UUID) of the book.
        title: The title of the book the reader asked you to save, as you have been calling it.
        justification: One or two sentences, at most 500 characters, on why THIS book fits
            this reader, drawn from what you told them. About this book only. Longer text is
            not stored (the book is still saved, and the reply says so).
        because_tropes: Optional. Up to 3 tropes of this book that drove the match, spelled
            exactly as a tool returned them for it. Others are dropped.
        because_title: Optional. The exact title of one book from the reader's history or
            To Read list that this book echoes. Dropped if it is in neither.
    """
    uuid_obj = _parse_uuid(work_id)
    if uuid_obj is None:
        return f"Error: work_id must be a valid UUID, got {work_id!r}."
    if not isinstance(title, str) or not title.strip():
        return (
            "Error: not saved (missing_title). Pass the title of the book the reader asked you to save,"
            " together with its work_id."
        )
    user_id = get_required_user_id()  # before try: unset context must raise, not soft-fail (ADR-048)
    conversation_id, turn_id = turn_context.get_turn()
    # A justification that is not text is no justification; it must not fail the save.
    rationale, justification_problem = check_justification(
        justification if isinstance(justification, str) else "", tool="save_to_read"
    )
    try:
        with db_manager.get_session() as session:
            catalog_title = session.execute(select(Work.title).where(Work.id == uuid_obj)).scalar_one_or_none()
            if catalog_title is None:
                return f"Error: no work exists with id {work_id}."
            # Before anything is written: a mismatch leaves no entry, no pitch and no
            # cleared dismissal behind.
            mismatch = title_problem(uuid_obj, title, catalog_title, session)
            if mismatch is not None:
                reason, what = mismatch
                return f"Error: not saved ({reason}): {what}. {_SAVE_MISMATCH_HELP}"
            # The same lock as present_recommendations: a save may record a pitch, which
            # takes the turn's next position.
            advisory_xact_lock(session, PRESENT_LOCK_NAMESPACE, str(user_id))
            pitch = pitches.latest_pitch(session, user_id=user_id, work_id=uuid_obj)
            # Entry before pitch: the same lock order as every other writer (toread.service).
            entry, created = toread.save(
                session,
                user_id=user_id,
                work_id=uuid_obj,
                source="chat",
                suggestion_id=pitch.id if pitch else None,
            )
            supplied = pitches.supplies_because(because_tropes, because_title)
            kept_tropes, kept_title = pitches.validate_because(
                session,
                user_id=user_id,
                work_id=uuid_obj,
                because_tropes=because_tropes,
                because_title=because_title,
            )
            if pitch is None:
                # The reader asked for a book that was never presented. The save is the
                # pitch: it carries the reason the card shows, and its turn id puts the
                # book's row under this reply. No cooldown or dismissal gate applies to
                # an explicit request (and with no pitch row there is no dismissal).
                pitch, _new = pitches.record_pitch(
                    session,
                    user_id=user_id,
                    work_id=uuid_obj,
                    justification=rationale,
                    conversation_id=conversation_id,
                    turn_id=turn_id,
                    turn_position=_next_turn_position(session, user_id, turn_id, turn_context.pending_moves()),
                    because_tropes=kept_tropes,
                    because_title=kept_title,
                )
                toread.link_pitch(session, entry, pitch.id)
                reason_added = rationale is not None or bool(kept_tropes or kept_title)
            else:
                # An earlier pitch keeps its words. Only what it lacks is filled in, and
                # the two because-reasons only together, so they come from one call.
                reason_added = False
                if rationale and not (pitch.justification or "").strip():
                    pitch.justification = rationale
                    reason_added = True
                if not pitch.because_tropes and not pitch.because_title and (kept_tropes or kept_title):
                    pitch.because_tropes = kept_tropes
                    pitch.because_title = kept_title
                    reason_added = True
            session.flush()
            if created:
                reply = f"Saved '{catalog_title}' to the To Read list."
            elif reason_added:
                reply = f"'{catalog_title}' is already on the To Read list. Its card now has the reason you gave."
            else:
                reply = f"'{catalog_title}' is already on the To Read list — nothing to do."
            if supplied:
                # what the card holds, so the Librarian never claims a dropped reason
                reply += (
                    f" Reasons on its card: tropes {list(pitch.because_tropes or [])},"
                    f" because of {pitch.because_title!r}."
                )
            if justification_problem:
                reply += f" But the {justification_problem}"
            return reply
    except Exception as e:  # noqa: BLE001 - tool surface: report, don't crash the agent loop
        return f"Error saving to the To Read list: {e}"


_SUGGESTION_STATUSES = ("Dismissed", "Removed")


@mcp.tool()
def update_suggestion_status(work_id: str, status: str, title: str) -> str:
    """Act on the reader's feedback about one book.

    'Dismissed' = the reader said the book is not for them. It is remembered: the book is
    not offered again unless they ask for it, and it comes off their To Read list if it was
    there. 'Removed' = take it off the To Read list for now. That is neutral, not negative
    feedback: nothing is remembered and the book may be recommended again later.

    The title is checked against the catalog title of work_id. If it names a different book
    (another volume of the series, for example) NOTHING is changed and the reply says which
    book that work_id is. The reply names the catalog title of the book that was changed.

    Args:
        work_id: Catalog id (UUID) of the book.
        status: 'Dismissed' or 'Removed'.
        title: The title of the book the reader was talking about.
    """
    uuid_obj = _parse_uuid(work_id)
    if uuid_obj is None:
        return f"Error: work_id must be a valid UUID, got {work_id!r}."
    canonical = _normalize_status(status, _SUGGESTION_STATUSES)
    if canonical is None:
        return f"Error: status must be one of {', '.join(_SUGGESTION_STATUSES)}; got {status!r}."
    if not isinstance(title, str) or not title.strip():
        return (
            "Error: nothing changed (missing_title). Pass the title of the book the reader was talking about,"
            " together with its work_id."
        )
    user_id = get_required_user_id()  # before try: unset context must raise, not soft-fail (ADR-048)
    try:
        with db_manager.get_session() as session:
            catalog_title = session.execute(select(Work.title).where(Work.id == uuid_obj)).scalar_one_or_none()
            if catalog_title is None:
                return f"Error: no work exists with id {work_id}."
            # A dismissal has no expiry: it must land on the book the reader meant.
            mismatch = title_problem(uuid_obj, title, catalog_title, session)
            if mismatch is not None:
                reason, what = mismatch
                return f"Error: nothing changed ({reason}): {what}. {_STATUS_MISMATCH_HELP}"
            # Entry before pitch: the same lock order as every other writer (toread.service).
            off_list = toread.remove_for_work(session, user_id=user_id, work_id=uuid_obj)
            if canonical == "Removed":
                if off_list:
                    return f"Took '{catalog_title}' off the To Read list."
                return f"'{catalog_title}' is not on the To Read list — nothing to do."
            pitch = pitches.latest_pitch(session, user_id=user_id, work_id=uuid_obj)
            if pitch is None:
                if off_list:
                    return f"Took '{catalog_title}' off the To Read list."
                return f"No pitch or To Read entry found for '{catalog_title}' — nothing to do."
            pitches.dismiss(session, user_id=user_id, pitch_id=pitch.id)
            reply = f"Marked '{catalog_title}' as Not for me."
            return f"{reply} It was also taken off the To Read list." if off_list else reply
    except Exception as e:
        return f"Error updating suggestion status: {str(e)}"


def _lift_ranked(
    user_counts: dict[str, int], catalog_counts: dict[str, int], user_works: int, catalog_works: int, limit: int
) -> list[str]:
    """Rank tropes by lift: (user share) / (catalog share), +1-smoothed on the catalog
    side so a trope the catalog barely has can't divide by ~zero. Ties break by raw user
    count (desc), then name (asc) for determinism."""
    if user_works == 0 or catalog_works == 0:
        return []

    def lift(name: str, count: int) -> float:
        user_share = count / user_works
        catalog_share = (catalog_counts.get(name, 0) + 1) / (catalog_works + 1)
        return user_share / catalog_share

    ranked = sorted(user_counts.items(), key=lambda item: (-lift(item[0], item[1]), -item[1], item[0]))
    return [name for name, _ in ranked[:limit]]


@mcp.tool()
def get_user_trope_preferences(limit: int = 20) -> list[str]:
    """Aggregates the user's frequent tropes from REAL (justified) scout links only,
    ranked by lift vs the catalog baseline (how much the user over-indexes on a trope
    relative to how common it is catalog-wide) rather than raw link frequency. This keeps
    genuine over-indexed favorites at the top while deflating tropes that are merely
    ubiquitous (fallback-pollution attractors — see #125/#70).

    Known, accepted limitation: real scout links with NULL justification (saved before
    justification was tracked) are under-counted here PERMANENTLY — the #70 repair
    deliberately spares them (it deletes only links re-derivable from the work's
    genres/moods), so they remain NULL-justified and invisible to this aggregation.
    Acceptable for a preference ranking; revisit only if legacy-heavy profiles look thin.
    """
    user_id = get_required_user_id()
    with db_manager.get_session() as session:
        justified = WorkTrope.justification.isnot(None)
        approved = Trope.status == TROPE_APPROVED  # GH #204: proposed/rejected tropes are not read

        # Tropes present in books the user has read, and how many DISTINCT works link
        # each one (a work read twice must not double-count).
        user_counts = dict(
            session.query(Trope.name, func.count(func.distinct(WorkTrope.work_id)))
            .join(WorkTrope, WorkTrope.trope_id == Trope.id)
            .join(Work, Work.id == WorkTrope.work_id)
            .join(Edition, Edition.work_id == Work.id)
            .join(ReadingHistory, ReadingHistory.edition_id == Edition.id)
            .filter(ReadingHistory.user_id == user_id, justified, approved)
            .group_by(Trope.name)
            .all()
        )

        user_works = (
            session.query(func.count(func.distinct(Edition.work_id)))
            .join(ReadingHistory, ReadingHistory.edition_id == Edition.id)
            .filter(ReadingHistory.user_id == user_id)
            .scalar()
            or 0
        )

        # Catalog-wide baseline, restricted to tropes the user actually has (only those
        # can rank), over ALL justified links (not just this user's).
        catalog_counts = dict(
            session.query(Trope.name, func.count(func.distinct(WorkTrope.work_id)))
            .join(WorkTrope, WorkTrope.trope_id == Trope.id)
            .filter(justified, approved, Trope.name.in_(user_counts.keys()))
            .group_by(Trope.name)
            .all()
        )

        catalog_works = (
            session.query(func.count(func.distinct(WorkTrope.work_id)))
            .join(Trope, Trope.id == WorkTrope.trope_id)
            .filter(justified, approved)
            .scalar()
            or 0
        )

        return _lift_ranked(user_counts, catalog_counts, user_works, catalog_works, limit)


def _raised_at(error: BaseException) -> str:
    """``module:line`` of the innermost frame of an exception's traceback; no message, no values."""
    tb = error.__traceback__
    if tb is None:
        return "unknown"
    while tb.tb_next is not None:
        tb = tb.tb_next
    return f"{tb.tb_frame.f_globals.get('__name__', 'unknown')}:{tb.tb_lineno}"


def _read_reader_profile(*, rated_genres: bool) -> dict:
    user_id = get_required_user_id()  # before try: an unset context must raise, not soft-fail (ADR-048)
    try:
        with db_manager.get_session() as session:
            inputs = reader_profile_reads.load_inputs(session, user_id)
        # Built after the session closes: the arithmetic needs no connection.
        return reader_profile_ranking.build_profile(inputs, rated_genres=rated_genres)
    except Exception as error:  # noqa: BLE001 - the Analyst answers from the request instead (GH #258)
        # The class and where it was raised, so a failure that repeats for one reader can be
        # found. Never the message: a driver error quotes the statement and its parameters.
        logger.warning(
            "get_reader_profile could not read the profile (%s at %s); returning an error result",
            type(error).__name__,
            _raised_at(error),
        )
        return {"error": "The reader's profile could not be read. Work from the reader's request alone."}


@mcp.tool()
def get_reader_profile() -> dict:
    """The reader's taste profile, from the books they have read and how they rated them.
    Names and counts only.

    - books_read, books_rated: how many books it rests on.
    - basis: "ratings" (enough rated books to show likes and dislikes), "reads_only" (too few
      ratings: the order means "reads often") or "thin" (few books: weak evidence).
    - tropes: strongest evidence of liking first. Each has books (how many of the reader's
      books carry it), liked (rated above their usual) and rated_low (rated below it).
    - genres: what they read most, with book counts; not what they liked.
    - style: books_tagged, usual (their usual tag per style scale) and tags (other approved
      style tags, counted and ordered like tropes).
    - disliked: true marks an entry they read but did not enjoy; rated_low alone does not say so.
    """
    return _read_reader_profile(rated_genres=False)


_COUNTED_GENRES_DOC = "- genres: what they read most, with book counts; not what they liked."
_RATED_GENRES_DOC = """- genres: the genres they read, each with books, liked and rated_low as for tropes. A genre
  read often can stand high although it was rated low: read the counts."""


@_offered_as(get_reader_profile, inspect.getdoc(get_reader_profile).replace(_COUNTED_GENRES_DOC, _RATED_GENRES_DOC))
def get_reader_profile_with_genres() -> dict:
    return _read_reader_profile(rated_genres=True)


# An empty answer read like a book about which nothing is known, and the Critic judged it as one (GH #182).
_NOT_OPENED_REPLY = (
    "No book was opened, so this says nothing about the book. What you passed is neither the id of a catalog"
    " book nor the title of exactly one book found in this turn. Pass the book's id exactly as a search returned it."
    " If it has none, say that the book could not be opened; do not keep trying."
)


@mcp.tool()
def get_work_details(work_id: str) -> dict:
    """Returns metadata, tropes and the style profile of a work.

    `styles` maps every style field to a LIST of tags from the approved vocabulary, e.g.
    {"pacing": ["Fast-Paced"], "tone": ["Dark", "Gritty"], "humor_style": []}: these are the
    book's own values, an empty list means nothing is known for that field, and nothing is
    filled in from the author. A book not style-tagged yet has every field empty."""
    # An agent may pass a title instead of a UUID: the Librarian names books to the Critic by
    # title, and a book from the web may have no id at all. Anything that names no book must
    # open none rather than crash the run (the psycopg2 UUID cast would otherwise raise).
    uuid_obj = _parse_uuid(work_id)
    by_title = uuid_obj is None
    if by_title:
        uuid_obj = _found_by_title(work_id)
    not_opened = {} if turn_context.found_books() is None else {"error": _NOT_OPENED_REPLY}
    if uuid_obj is None:
        return not_opened

    with db_manager.get_session() as session:
        work = session.query(Work).filter_by(id=uuid_obj).first()
        if not work:
            return not_opened

        tropes = [
            {
                "name": wt.trope.name,
                "description": wt.trope.description,
                "relevance": wt.relevance_score,
                "justification": wt.justification,
            }
            for wt in work.tropes
            if wt.trope.status == TROPE_APPROVED  # GH #204: proposed/rejected tropes are not read
        ]

        # The work's own tags per field, with no author overlay (GH #72); none when untagged.
        styles = style_reads.names_by_field(style_reads.work_style_tags(session, [work.id]).get(work.id, {}))

        # Says which book the title opened: the caller sent no id to hold the answer against.
        opened = {"work_id": str(work.id), "authors": [c.author.name for c in work.contributors]} if by_title else {}
        return {
            **opened,
            "title": work.title,
            "description": work.description,
            "genres": work.genres,
            "tropes": tropes,
            "styles": styles,
        }


def look_up_book(
    title: str,
    author: str,
    fmt: str,
    may_store: Callable[[dict], bool] | None = None,
    *,
    sources_at_once: bool = False,
) -> tuple[UUID, bool] | None:
    """The catalog's book of this title and author, looked up and stored if it is new: the body of
    `enrich_and_persist_work`, which the search for books (`ideas/finds.py`, GH #347) uses as well.
    The deep pass of a new book is queued here, so no caller can forget it.

    Args:
        title: The title.
        author: The author.
        fmt: A canonical format.
        may_store: Says whether a new book may be stored (`two_phase.enrich_fast`).
        sources_at_once: Ask the book sources at the same time (`two_phase.enrich_fast`): the
            search for books alone, which waits under a time limit (GH #347).

    Returns:
        (work id, whether it is new), or None when the title did not resolve or may not be stored.

    Raises:
        Exception: Whatever the look-up raised.
    """
    wishes: dict[str, object] = {} if may_store is None else {"may_store": may_store}
    if sources_at_once:
        wishes["sources_at_once"] = True
    resolved = two_phase.enrich_fast(title, author, fmt, **wishes)
    if resolved is None:
        return None
    work_id, created = resolved
    if created:
        try:
            enqueue_enrichment(str(work_id), user_id=_current_user_id_or_none())
        except Exception:  # noqa: BLE001 - deep pass is best-effort; fast data already persisted
            logger.exception("deep-enrichment enqueue failed for work %s", work_id)
    # Under the title the model used, which is the one it will repeat, not the catalog's.
    turn_context.note_found([{"id": str(work_id), "title": title, "authors": [author]}])
    return work_id, created


@mcp.tool()
def enrich_and_persist_work(title: str, author: str, format: str = "ebook") -> str | None:
    """De-dup a discovered book against the catalog; if new, run the FAST scouts and
    persist immediately, then queue the deep pass (tropes/styles) via Cloud Tasks —
    the same two-phase path bulk import uses (GH #93/#94: the old all-scouts inline run
    blocked the event loop for minutes). Returns the work_id, or None if the title did
    not resolve. format is one of ebook, audiobook, paperback, hardcover (default ebook);
    any other value returns a string starting "Error:" and nothing is looked up or written.
    A NEWLY persisted work has no trope/style fingerprint until the deep
    pass lands (~1-2 min): tell the user you are still investigating it, and do not
    anchor trope-based recommendations on it this turn. This is the single write
    surface for discoveries — a future authorization layer (SEC-002) wraps here."""
    # SEC-002: this is a write path fed by web-derived strings — validate shape upfront.
    if not _valid_name(title):
        logger.warning("enrich_and_persist_work rejected invalid title %r", title)
        return None
    if not _valid_name(author):
        logger.warning("enrich_and_persist_work rejected invalid author %r", author)
        return None
    # Before the look-up, so that it stands however that ends, and while it still runs.
    turn_context.note_found([{"id": None, "title": title, "authors": [author]}])
    fmt = canonical_format(format) if format is not None and str(format).strip() else "ebook"
    if fmt is None:
        logger.warning("enrich_and_persist_work rejected unrecognised format %r", format)
        return f"Error: format must be one of {FORMAT_CHOICES}; got {format!r}. Nothing was written."
    try:
        resolved = look_up_book(title, author, fmt)
        return None if resolved is None else str(resolved[0])
    except Exception:  # noqa: BLE001 - degrade gracefully, never crash the agent loop
        logger.exception("enrich_and_persist_work failed for %r by %r", title, author)
        return None


if __name__ == "__main__":
    mcp.run()
