"""How every reader of style data reads the tag tables (GH #72, #82, #178; ADR-076, ADR-087).

THE TAGGED RULE, stated once: a work is "tagged" when it has a `style_scout_records` row
whose outcome is `tagged`. A tagged work is read from the tag tables. Any other work (never
scouted, or scouted with not enough evidence) has no style: it scores nothing on a style
request, shows no style tags and adds nothing to a radar or a cloud. Until ADR-087 such a
work was read from the legacy `styles` tables; those are archived and nothing reads them.
`tagged_work_exists` and `work_style_tags` are the only places the rule is written; a
reader asks them and never re-implements it.

Nothing here writes, calls a model or calls the network. A caller that needs a request
embedded passes its own embedder.

What takes part in book matching. A tagged work's own approved tags, weighted by where they
came from (`EVIDENCE_WEIGHT`, `MEMORY_WEIGHT`), plus its authors' blended profile at
`AUTHOR_PROFILE_WEIGHT` in the fields where the book itself has no tag. Narrator and
edition tags cannot take part: the statements read `work_style_tags` and
`author_style_tags`, and the database pins both to the `book` scope.

Scoring a tagged work against a style request. Each requested style is mapped to a tag: an
exact tag name (any spelling the vocabulary's match key accepts) at similarity 1, otherwise
the nearest approved book tag by embedding at its cosine similarity. A work's score is

    mean over the requested styles of  1 - similarity x weight      (1 when it has no such tag)

which is a cosine distance when one style is asked for and the book carries the tag on
evidence, and grows toward 1 as fewer of the requested styles are met. It is deliberately on
the scale the trope arm uses (lower is better), so one pool holds works found by either arm
and the exclusion rule keeps comparing distances.

Residuals, named so nobody assumes otherwise:

* An untagged work (no evidence found, or not scouted yet) can be found by its tropes but
  never by a style request, and a style exclusion cannot remove it (no tag to measure).
* A requested style that is not a style at all still maps to its nearest tag (there is no
  similarity floor); the low similarity keeps such a match far down the pool.
* A tagged work whose tags are all still `proposed` reads as a work with no style.
* The author signal is the stored blended profile, so it is as fresh as the service's last
  recompute (see `service.py`).
* Scores are computed in Python over the link rows of the matched tags: linear in the
  catalog per requested style. Fine at a catalog of thousands; measure before it is not.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from uuid import UUID

import numpy as np
from sqlalchemy import exists, func, select
from sqlalchemy.orm import Session

from agentic_librarian.db.models import (
    AuthorStyleTag,
    StyleScoutRecord,
    StyleVocabularyTag,
    WorkContributor,
    WorkStyleTag,
)
from agentic_librarian.style_vocab import radar, service
from agentic_librarian.style_vocab.merge import EVIDENCE, MEMORY
from agentic_librarian.style_vocab.service import APPROVED, AUTHOR_ROLE, TAGGED, TagView
from agentic_librarian.style_vocab.validation import match_key
from agentic_librarian.style_vocab.vocabulary import SEED_VOCABULARY, Entity, Vocabulary

# How much a tag counts in matching, by where it came from. A tag read off web evidence is
# the book's own record; a tag from the model's gated memory is a recollection nothing
# checked. The author's profile says what the author usually writes, not what this book is,
# so it counts for half a memory tag and only where the book is silent: it can never
# outweigh, or contradict, any tag the book carries itself.
EVIDENCE_WEIGHT = 1.0
MEMORY_WEIGHT = 0.6
AUTHOR_PROFILE_WEIGHT = 0.3

PROVENANCE_WEIGHTS: Mapping[str, float] = {EVIDENCE: EVIDENCE_WEIGHT, MEMORY: MEMORY_WEIGHT}

BOOK_SCOPE = service.SCOPES[Entity.WORK]

Embedder = Callable[[str], Sequence[float]]


class TagMappingError(RuntimeError):
    """A style request could not be mapped to tags (tag embeddings missing, or the request
    could not be embedded). The caller leaves the styles out of that search."""


@dataclass(frozen=True)
class MatchedTag:
    """A vocabulary tag a requested style was mapped to, and how close the match is."""

    vocabulary_id: UUID
    field: str
    name: str
    similarity: float


@dataclass(frozen=True)
class TargetMatch:
    """One requested style and the tag(s) it means. Several only when one exact name is a
    tag of more than one field; a work carrying any of them meets the request."""

    target: str
    tags: tuple[MatchedTag, ...]


# --- the fallback rule ------------------------------------------------------------------------------


def tagged_work_exists(work_id_column):
    """SQL predicate: the work in ``work_id_column`` is tagged (the fallback rule)."""
    return exists().where(StyleScoutRecord.work_id == work_id_column, StyleScoutRecord.outcome == TAGGED)


def any_tagged_work_select():
    return select(exists().where(StyleScoutRecord.work_id.is_not(None), StyleScoutRecord.outcome == TAGGED))


def any_tagged_work(session: Session) -> bool:
    """Whether any work is tagged. While none is, no work has a style to match."""
    return session.execute(any_tagged_work_select()).scalar() is True


def tagged_work_ids_select(work_ids: Sequence[UUID]):
    return select(StyleScoutRecord.work_id).where(
        StyleScoutRecord.work_id.in_(work_ids), StyleScoutRecord.outcome == TAGGED
    )


def tagged_work_ids(session: Session, work_ids: Iterable[UUID]) -> set[UUID]:
    """Which of ``work_ids`` are tagged."""
    ids = list(dict.fromkeys(work_ids))
    if not ids:
        return set()
    return set(session.execute(tagged_work_ids_select(ids)).scalars())


def work_style_tags(session: Session, work_ids: Iterable[UUID]) -> dict[UUID, dict[str, list[TagView]]]:
    """The visible tags of the tagged works among ``work_ids``, by field.

    Args:
        session: An open session.
        work_ids: Works to look at.

    Returns:
        One entry per TAGGED work: ``{field: [tags]}``, approved tags only, evidence before
        memory and then by name. A tagged work with no visible tag maps to ``{}``. A work
        that is absent is untagged: it has no style.
    """
    tagged = tagged_work_ids(session, work_ids)
    if not tagged:
        return {}
    tags = service.read_tags(session, Entity.WORK, tagged)
    return {work_id: tags.get(work_id, {}) for work_id in tagged}


# --- shapes for the API and the agents --------------------------------------------------------------


def names_by_field(
    tags: Mapping[str, Sequence[TagView]], vocabulary: Vocabulary = SEED_VOCABULARY
) -> dict[str, list[str]]:
    """Every work field, in vocabulary order, with its tag names; an empty field is ``[]``."""
    return {f.name: [tag.name for tag in tags.get(f.name, ())] for f in vocabulary.fields_for(Entity.WORK)}


def style_entries(
    tags: Mapping[str, Sequence[TagView]], vocabulary: Vocabulary = SEED_VOCABULARY
) -> list[dict[str, str]]:
    """One ``{attribute, name}`` per tag, a field's tags together, fields in vocabulary order."""
    return [
        {"attribute": field_name, "name": name}
        for field_name, names in names_by_field(tags, vocabulary).items()
        for name in names
    ]


def radar_axis_scores(
    tags: Mapping[str, Sequence[TagView]], vocabulary: Vocabulary = SEED_VOCABULARY
) -> dict[str, float]:
    """Radar axis to a 0-1 score for one tagged work: scale step / (steps - 1). An axis whose
    field the work has no tag in is absent."""
    scores = radar.score_position(names_by_field(tags, vocabulary), vocabulary)
    return {f.radar_axis: scores[f.name] for f in radar.radar_fields(vocabulary) if scores.get(f.name) is not None}


def cloud_fields(vocabulary: Vocabulary = SEED_VOCABULARY) -> tuple[str, ...]:
    """The work fields the Analysis style cloud counts."""
    return tuple(f.name for f in vocabulary.fields_for(Entity.WORK) if f.cloud)


def cloud_tag_names(tags: Mapping[str, Sequence[TagView]], vocabulary: Vocabulary = SEED_VOCABULARY) -> list[str]:
    """Every tag of the cloud fields on one tagged work."""
    return [tag.name for field_name in cloud_fields(vocabulary) for tag in tags.get(field_name, ())]


# --- mapping a request to tags ----------------------------------------------------------------------


def nearest_tag_select(vector: Sequence[float]):
    """The approved book tag nearest a request vector. Ties resolve by field then name."""
    distance = StyleVocabularyTag.embedding.cosine_distance(vector).label("distance")
    return (
        select(StyleVocabularyTag.id, StyleVocabularyTag.field, StyleVocabularyTag.name, distance)
        .where(
            StyleVocabularyTag.entity == BOOK_SCOPE,
            StyleVocabularyTag.status == APPROVED,
            StyleVocabularyTag.embedding.is_not(None),
        )
        .order_by(distance, StyleVocabularyTag.field, StyleVocabularyTag.name)
        .limit(1)
    )


def unembedded_book_tags_select():
    return (
        select(func.count())
        .select_from(StyleVocabularyTag)
        .where(
            StyleVocabularyTag.entity == BOOK_SCOPE,
            StyleVocabularyTag.status == APPROVED,
            StyleVocabularyTag.embedding.is_(None),
        )
    )


def book_tag_embeddings_complete(session: Session) -> bool:
    """Whether every approved book tag has its embedding. A nearest-tag lookup over a partly
    embedded vocabulary would silently pick from the embedded part only."""
    return session.execute(unembedded_book_tags_select()).scalar() == 0


def _approved_book_tags_select():
    return (
        select(StyleVocabularyTag.id, StyleVocabularyTag.field, StyleVocabularyTag.name, StyleVocabularyTag.match_key)
        .where(StyleVocabularyTag.entity == BOOK_SCOPE, StyleVocabularyTag.status == APPROVED)
        .order_by(StyleVocabularyTag.field, StyleVocabularyTag.name)
    )


def map_targets(session: Session, targets: Sequence[str], embed: Embedder) -> list[TargetMatch]:
    """Map each requested style to vocabulary tags.

    An exact tag name (compared by match key, so "fast paced" is Fast-Paced) needs no
    embedding. Anything else is embedded and mapped to the nearest approved book tag.

    Args:
        session: An open session.
        targets: The requested styles, free text or exact tags.
        embed: Embeds a request in the space the tag embeddings are stored in.

    Returns:
        One match per non-blank target, in order.

    Raises:
        TagMappingError: A free-text target needs the tag embeddings and they are not
            all stored, or the target could not be embedded.
    """
    wanted = [t for t in targets if isinstance(t, str) and t.strip()]
    if not wanted:
        return []
    by_key: dict[str, list[MatchedTag]] = {}
    for tag_id, field_name, name, key in session.execute(_approved_book_tags_select()):
        by_key.setdefault(key, []).append(MatchedTag(tag_id, field_name, name, 1.0))
    matches: list[TargetMatch] = []
    embeddings_checked = False
    for target in wanted:
        exact = by_key.get(match_key(target))
        if exact:
            matches.append(TargetMatch(target, tuple(exact)))
            continue
        if not embeddings_checked:
            if not book_tag_embeddings_complete(session):
                raise TagMappingError("not every approved book tag is embedded")
            embeddings_checked = True
        try:
            vector = list(embed(target))
        except Exception as exc:  # noqa: BLE001 - any embed failure leaves the styles unmatched
            raise TagMappingError(f"could not embed {target!r}") from exc
        row = session.execute(nearest_tag_select(vector)).first()
        if row is None:
            raise TagMappingError("the vocabulary has no embedded book tag")
        matches.append(TargetMatch(target, (MatchedTag(row.id, row.field, row.name, 1.0 - float(row.distance)),)))
    return matches


# --- scoring (pure) ---------------------------------------------------------------------------------


def carried_weights(
    own: Iterable[tuple[UUID, UUID, str, str]],
    author: Iterable[tuple[UUID, UUID, str]] = (),
    own_fields: Mapping[UUID, Iterable[str]] | None = None,
) -> dict[UUID, dict[UUID, float]]:
    """How much each tag counts on each work.

    Args:
        own: ``(work id, vocabulary id, field, provenance)`` for the works' own tags.
        author: ``(work id, vocabulary id, field)`` for tags of the works' authors' profiles.
        own_fields: The fields each work has a tag of its own in, when ``own`` is only part
            of the works' tags. Defaults to the fields seen in ``own``.

    Returns:
        ``{work id: {vocabulary id: weight}}``. An own tag counts by its provenance. An
        author-profile tag counts `AUTHOR_PROFILE_WEIGHT`, and only in a field where the
        work has no tag of its own.
    """
    weights: dict[UUID, dict[UUID, float]] = {}
    seen_fields: dict[UUID, set[str]] = {}
    for work_id, vocabulary_id, field_name, provenance in own:
        weight = PROVENANCE_WEIGHTS[provenance]
        tags = weights.setdefault(work_id, {})
        tags[vocabulary_id] = max(weight, tags.get(vocabulary_id, 0.0))
        seen_fields.setdefault(work_id, set()).add(field_name)
    fields: Mapping[UUID, Iterable[str]] = seen_fields if own_fields is None else own_fields
    for work_id, vocabulary_id, field_name in author:
        if field_name in fields.get(work_id, ()):
            continue
        weights.setdefault(work_id, {}).setdefault(vocabulary_id, AUTHOR_PROFILE_WEIGHT)
    return weights


def overlap_distance(matches: Sequence[TargetMatch], weights: Mapping[UUID, float]) -> float | None:
    """A work's distance from a style request (module docstring); None when it meets none of it.

    Args:
        matches: The request, mapped to tags.
        weights: The work's tags and how much each counts.
    """
    if not matches:
        return None
    met = [max((tag.similarity * weights.get(tag.vocabulary_id, 0.0) for tag in m.tags), default=0.0) for m in matches]
    if not any(met):
        return None
    return sum(1.0 - value for value in met) / len(matches)


def rank_by_overlap(
    matches: Sequence[TargetMatch], weights: Mapping[UUID, Mapping[UUID, float]], limit: int | None = None
) -> list[tuple[UUID, float]]:
    """Works that meet any of the request, nearest first. Equal scores order by work id, so
    the same request always returns the same list."""
    scored = [
        (work_id, distance)
        for work_id, tags in weights.items()
        if (distance := overlap_distance(matches, tags)) is not None
    ]
    scored.sort(key=lambda item: (item[1], str(item[0])))
    return scored if limit is None else scored[:limit]


def raw_exclusion_distance(matches: Sequence[TargetMatch], carried: Iterable[UUID]) -> float | None:
    """How close a work's own tags come to any excluded style; None when it carries none.

    Provenance does not soften an exclusion: a tag the reader asked to avoid counts in full
    whether it came from evidence or memory (weak evidence earns no protection from the
    reader's "not that")."""
    have = set(carried)
    distances = [1.0 - tag.similarity for m in matches for tag in m.tags if tag.vocabulary_id in have]
    return min(distances) if distances else None


# --- reading for scoring ----------------------------------------------------------------------------


def own_tag_rows_select(*, work_ids: Sequence[UUID] | None = None, vocabulary_ids: Sequence[UUID] | None = None):
    """A tagged work's own visible tags: (work id, vocabulary id, field, provenance)."""
    statement = (
        select(WorkStyleTag.work_id, WorkStyleTag.vocabulary_id, WorkStyleTag.field, WorkStyleTag.provenance)
        .join(StyleVocabularyTag, StyleVocabularyTag.id == WorkStyleTag.vocabulary_id)
        .where(StyleVocabularyTag.status == APPROVED, tagged_work_exists(WorkStyleTag.work_id))
    )
    if work_ids is not None:
        statement = statement.where(WorkStyleTag.work_id.in_(work_ids))
    if vocabulary_ids is not None:
        statement = statement.where(WorkStyleTag.vocabulary_id.in_(vocabulary_ids))
    return statement


def author_profile_rows_select(*, work_ids: Sequence[UUID] | None = None, vocabulary_ids: Sequence[UUID] | None = None):
    """Tags of the blended profiles of a tagged work's authors: (work id, vocabulary id, field)."""
    statement = (
        select(WorkContributor.work_id, AuthorStyleTag.vocabulary_id, AuthorStyleTag.field)
        .join(AuthorStyleTag, AuthorStyleTag.author_id == WorkContributor.author_id)
        .join(StyleVocabularyTag, StyleVocabularyTag.id == AuthorStyleTag.vocabulary_id)
        .where(
            WorkContributor.role == AUTHOR_ROLE,
            StyleVocabularyTag.status == APPROVED,
            tagged_work_exists(WorkContributor.work_id),
        )
    )
    if work_ids is not None:
        statement = statement.where(WorkContributor.work_id.in_(work_ids))
    if vocabulary_ids is not None:
        statement = statement.where(AuthorStyleTag.vocabulary_id.in_(vocabulary_ids))
    return statement


def own_fields_select(work_ids: Sequence[UUID]):
    """The fields each work has a visible tag of its own in: (work id, field)."""
    return (
        select(WorkStyleTag.work_id, WorkStyleTag.field)
        .join(StyleVocabularyTag, StyleVocabularyTag.id == WorkStyleTag.vocabulary_id)
        .where(StyleVocabularyTag.status == APPROVED, WorkStyleTag.work_id.in_(work_ids))
        .distinct()
    )


def _matched_ids(matches: Sequence[TargetMatch]) -> list[UUID]:
    return list(dict.fromkeys(tag.vocabulary_id for m in matches for tag in m.tags))


def rank_tagged_works(
    session: Session,
    matches: Sequence[TargetMatch],
    limit: int | None,
    exclude_work_ids: Iterable[UUID] = (),
) -> list[tuple[UUID, float]]:
    """The tagged works that meet a style request, nearest first, at most ``limit``.

    Args:
        session: An open session.
        matches: The request, mapped to tags (`map_targets`).
        limit: How many to return; None for all of them.
        exclude_work_ids: Works that may not be returned.

    Returns:
        ``(work id, distance)``, lower is better; ties by work id.
    """
    vocabulary_ids = _matched_ids(matches)
    if not vocabulary_ids:
        return []
    excluded = set(exclude_work_ids)
    own = [row for row in session.execute(own_tag_rows_select(vocabulary_ids=vocabulary_ids)) if row[0] not in excluded]
    author = [
        row
        for row in session.execute(author_profile_rows_select(vocabulary_ids=vocabulary_ids))
        if row[0] not in excluded
    ]
    own_fields: dict[UUID, set[str]] = {}
    author_works = list(dict.fromkeys(row[0] for row in author))
    if author_works:
        for work_id, field_name in session.execute(own_fields_select(author_works)):
            own_fields.setdefault(work_id, set()).add(field_name)
    return rank_by_overlap(matches, carried_weights(own, author, own_fields), limit)


@dataclass(frozen=True)
class GenreStyleRank:
    """The style arm of a search that names genres (GH #334).

    Attributes:
        lifted: ``(work id, raw distance, score)`` of the works this search ranks, by score. The
            raw distance is `rank_tagged_works`'s; the score is that times the factor for a
            wanted work.
        cut_wanted: The wanted works the cut left out of ``lifted``, in the same form and order. A
            list short of wanted works is made up from them.
        today: What `rank_tagged_works` returns for the same request and limit: the cut the
            search makes when it names no genre.
    """

    lifted: list[tuple[UUID, float, float]]
    cut_wanted: list[tuple[UUID, float, float]]
    today: list[tuple[UUID, float]]


def rank_tagged_works_for_genres(
    session: Session,
    matches: Sequence[TargetMatch],
    limit: int,
    exclude_work_ids: Iterable[UUID],
    *,
    wanted_ids: Collection[UUID],
    factor: float,
    recent_ids: Collection[UUID],
) -> GenreStyleRank:
    """`rank_tagged_works` with the works of the wanted genres lifted, from the same rows.

    Args:
        session: An open session.
        matches: The request, mapped to tags (`map_targets`).
        limit: How many works ``lifted`` and ``today`` each hold at most.
        exclude_work_ids: Works that may be in none of the lists.
        wanted_ids: Works that carry a wanted genre.
        factor: What a wanted work's distance is multiplied by, between 0 and 1.
        recent_ids: Works the reader finished too recently. Left out of all but ``today``: they
            hold places there, and without them it would name books that search does not.

    Returns:
        The lists. A work at distance 0 stays there whatever the factor, so a wanted work can
        tie one that meets every style, and then goes first, but never pass it. Where enough works
        meet every style, no other wanted work is in ``lifted``; ``cut_wanted`` has them.
    """
    ranked = rank_tagged_works(session, matches, None, exclude_work_ids)
    lifted = [
        (work_id, raw, raw * factor if work_id in wanted_ids else raw)
        for work_id, raw in ranked
        if work_id not in recent_ids
    ]
    lifted.sort(key=lambda row: (row[2], row[0] not in wanted_ids, str(row[0])))
    return GenreStyleRank(
        lifted=lifted[:limit],
        cut_wanted=[row for row in lifted[limit:] if row[0] in wanted_ids],
        today=ranked[:limit],
    )


def exclusion_distances(
    session: Session, matches: Sequence[TargetMatch], work_ids: Iterable[UUID]
) -> dict[UUID, float]:
    """For the tagged works among ``work_ids`` that carry an excluded style: how close it is.

    Only a work's own tags are looked at; an author's profile never excludes a book."""
    ids = list(dict.fromkeys(work_ids))
    vocabulary_ids = _matched_ids(matches)
    if not ids or not vocabulary_ids:
        return {}
    carried: dict[UUID, set[UUID]] = {}
    for work_id, vocabulary_id, _field, _provenance in session.execute(
        own_tag_rows_select(work_ids=ids, vocabulary_ids=vocabulary_ids)
    ):
        carried.setdefault(work_id, set()).add(vocabulary_id)
    return {
        work_id: distance
        for work_id, have in carried.items()
        if (distance := raw_exclusion_distance(matches, have)) is not None
    }


def weighted_mean_vector(
    weights: Mapping[UUID, float], embeddings: Mapping[UUID, Sequence[float]]
) -> np.ndarray | None:
    """The weighted mean of a work's tag embeddings; None when none of its tags is embedded."""
    pairs = [
        (weight, embeddings[tag_id])
        for tag_id, weight in sorted(weights.items(), key=lambda kv: str(kv[0]))
        if tag_id in embeddings
    ]
    if not pairs:
        return None
    total = sum(weight for weight, _ in pairs)
    return np.sum([weight * np.asarray(vector, dtype=float) for weight, vector in pairs], axis=0) / total


def work_tag_vectors(session: Session, work_ids: Iterable[UUID]) -> dict[UUID, np.ndarray | None]:
    """One style vector per tagged work, for ranking a list against a request vector.

    The vector is the mean of the embeddings of the work's tags, weighted as in matching
    (own tags by provenance, the authors' profile where the book is silent).

    Args:
        session: An open session.
        work_ids: Works to look at.

    Returns:
        One entry per TAGGED work; None for a tagged work with no visible tag (it has no
        style to compare). A work that is absent is untagged and has no style. Empty when
        the tag embeddings are not all stored: style then takes no part in the ranking.
    """
    tagged = tagged_work_ids(session, work_ids)
    if not tagged or not book_tag_embeddings_complete(session):
        return {}
    ids = list(tagged)
    weights = carried_weights(
        session.execute(own_tag_rows_select(work_ids=ids)).all(),
        session.execute(author_profile_rows_select(work_ids=ids)).all(),
    )
    vocabulary_ids = list({tag_id for tags in weights.values() for tag_id in tags})
    embeddings: dict[UUID, Sequence[float]] = {}
    if vocabulary_ids:
        rows = session.execute(
            select(StyleVocabularyTag.id, StyleVocabularyTag.embedding).where(
                StyleVocabularyTag.id.in_(vocabulary_ids), StyleVocabularyTag.embedding.is_not(None)
            )
        )
        embeddings = {row.id: row.embedding for row in rows}
    return {work_id: weighted_mean_vector(weights.get(work_id, {}), embeddings) for work_id in tagged}
