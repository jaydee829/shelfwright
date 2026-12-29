"""Analysis surface (Lift 2 Stage 2). Four beta views over the user's reading history:
a reading snapshot, genre & mood mix, signature tropes, and authors & narrators. One
endpoint returns all four — at beta scale a single round trip
beats four. Aggregation is done in Python over the user's rows (small data); the
embedding-based trope fingerprint and ratings-over-time are future work. Identity comes
from the auth context; rows are filtered by user.id (ADR-048).

The signature tropes (GH #257, ADR-132) are not counted here: they are ranked by the chat
profile's function (``reader_profile.ranking.signature_tropes`` calls ``rank_tropes``) over the
profile's own rows (``reader_profile.reads.load_trope_inputs``). The lists themselves differ:
the page keeps only tropes on ``signature_min_books`` or more of the reader's books, the chat
keeps tropes on two, so a heavy reader's two lists can share few tropes (one of ten for the
189-book made-up reader). The other lists still count history rows, a re-read twice."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from datetime import UTC, datetime
from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session, joinedload

from agentic_librarian.api import analysis_style
from agentic_librarian.api.auth import AuthenticatedUser, get_current_user
from agentic_librarian.db.models import Edition, ReadingHistory, Work, WorkContributor
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.reader_profile import ranking
from agentic_librarian.reader_profile import reads as profile_reads
from agentic_librarian.style_vocab import reads as style_reads

router = APIRouter()
db_manager = DatabaseManager()

_TOP_N = 10
# The cloud sizes a signature trope by its place, from 1 for the first down to this for the
# tenth. Not by score: from first to tenth the score spans 1.5x for one made-up reader and 11x
# for another, and sized in proportion the 11x reader gets one large word and nine at the floor,
# the cloud #257 set out to fix. A short list keeps the steps of a full one.
CLOUD_WEIGHT_FLOOR = 0.25


def set_db_manager(new_manager: DatabaseManager) -> None:
    """Override the module db_manager (for tests) — the mcp/server.py pattern."""
    global db_manager
    db_manager = new_manager


def _ranked(counter: Counter) -> list[dict]:
    return [{"name": name, "count": count} for name, count in counter.most_common(_TOP_N)]


def cloud_weights(scores: Sequence[float]) -> list[float]:
    """A size from 1 down to ``CLOUD_WEIGHT_FLOOR`` for each place of a ranked list.

    Args:
        scores: The scores, best first.

    Returns:
        One weight per score. Equal scores share a weight, and the next score takes the weight
        of its own place, as a tied race places 1, 2, 2, 4.
    """
    step = (1 - CLOUD_WEIGHT_FLOOR) / (ranking.MAX_SIGNATURE_TROPES - 1)
    weights: list[float] = []
    place = 0
    for index, score in enumerate(scores):
        if index and score != scores[index - 1]:
            place = index
        weights.append(round(max(CLOUD_WEIGHT_FLOOR, 1 - place * step), 3))
    return weights


def signature_tropes(session: Session, user_id: UUID) -> tuple[int, list[dict]]:
    """The reader's signature tropes, as the page shows them.

    Args:
        session: An open session; the caller closes it.
        user_id: The reader.

    Returns:
        The minimum number of books a trope must be on, and for each trope its ``name``,
        ``count`` (how many of the reader's books carry it, each book once) and ``weight``
        (its size in the cloud, 0 to 1).
    """
    history, links, catalog = profile_reads.load_trope_inputs(session, user_id)
    minimum, items = ranking.signature_tropes(history, links, catalog, top_n=_TOP_N)
    weights = cloud_weights([item.score for item in items])
    return minimum, [
        {"name": item.name, "count": item.books, "weight": weight} for item, weight in zip(items, weights, strict=True)
    ]


@router.get("/analysis")
def get_analysis(user: AuthenticatedUser = Depends(get_current_user)):  # noqa: B008
    with db_manager.get_session() as session:
        rows = (
            session.query(ReadingHistory)
            .filter(ReadingHistory.user_id == user.id)  # my reading, not the commons (ADR-048)
            .options(
                # Flat chained loaders (repo convention — see recommendations.py / main.py).
                # The shared edition->work spine is merged by SQLAlchemy; collections use
                # selectinload to avoid joined-collection row inflation.
                joinedload(ReadingHistory.edition)
                .joinedload(Edition.work)
                .selectinload(Work.contributors)
                .joinedload(WorkContributor.author),
                joinedload(ReadingHistory.edition).selectinload(Edition.narrators),
            )
            .all()
        )

        this_year = datetime.now(UTC).year
        ratings = [r.user_rating for r in rows if r.user_rating is not None]
        formats: Counter = Counter()
        genres: Counter = Counter()
        moods: Counter = Counter()
        authors: Counter = Counter()
        narrators: Counter = Counter()
        author_names: set[str] = set()
        # GH #72, ADR-087: style comes from a work's tags; an untagged work adds nothing.
        tagged = style_reads.work_style_tags(session, {r.edition.work_id for r in rows})
        tagged_scores: list[dict[str, float]] = []
        tagged_names: list[list[str]] = []
        # GH #71: built from the contributors already loaded above, so the per-author radar
        # costs no query beyond the aggregate's, however many authors the reader has.
        author_reads: list[analysis_style.AuthorRead] = []

        for r in rows:
            edition = r.edition
            work = edition.work
            if edition.format:
                formats[edition.format] += 1
            for g in work.genres or []:
                genres[g] += 1
            for m in work.moods or []:
                moods[m] += 1
            work_scores = style_reads.radar_axis_scores(tagged[work.id]) if work.id in tagged else None
            credited: set[UUID] = set()
            for c in work.contributors:
                if c.role == "Author":
                    authors[c.author.name] += 1
                    author_names.add(c.author.name)
                    if c.author_id not in credited:
                        credited.add(c.author_id)
                        author_reads.append(
                            analysis_style.AuthorRead(str(c.author_id), c.author.name, work.id, work_scores)
                        )
            for narrator in edition.narrators:
                narrators[narrator.name] += 1
            if work_scores is not None:
                tagged_scores.append(work_scores)
                tagged_names.append(style_reads.cloud_tag_names(tagged[work.id]))

        style_radar = analysis_style.aggregate_radar(tagged_scores)
        radars_by_author = analysis_style.author_radars(author_reads, style_radar)
        style_cloud = analysis_style.aggregate_cloud(tagged_names)
        signature_min_books, top_tropes = signature_tropes(session, user.id)

        return {
            "snapshot": {
                "total_read": len(rows),
                "read_this_year": sum(1 for r in rows if r.date_completed and r.date_completed.year == this_year),
                "average_rating": round(sum(ratings) / len(ratings), 2) if ratings else None,
                "distinct_authors": len(author_names),
                "formats": _ranked(formats),
            },
            "genres": _ranked(genres),
            "moods": _ranked(moods),
            "top_tropes": top_tropes,
            "signature_min_books": signature_min_books,
            "authors": _ranked(authors),
            "narrators": _ranked(narrators),
            "style_radar": style_radar,
            "style_cloud": style_cloud,
            "author_radars": radars_by_author,
        }
