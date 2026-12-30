"""The catalog searched for each of the Analyst's ideas by itself (GH #347, ADR-122).

One idea's answer is an `IdeaResult`: the good matches that may be offered as new, best first, each with what
it shares with the idea; books to read again; and, when there are too few to choose from, the nearest books, kept
apart and named as such. What a good match is stands in `match`; what was asked for and refused is read in
`phrases`. None of it decides whether the web is searched: that happens for every idea (the owner, 2026-12-28).

`CatalogAnswer.to_check` names everything the reader asked for and refused, for whoever ranks the books: the Critic,
and the Librarian until the Critic is a fixed step (GH #360). This search is the first check and not the only one.

A book is left out, whatever it shares, when

- it is on the reader's To Read list, marked "Not for me" or pitched lately (`pitches.excluded_work_ids`, the
  one rule of every search);
- a name shows it to have what the reader refuses, or it is a true story where they asked for a novel, or the
  reverse;
- they have read it, unless it may be offered as a re-read; a book at a volume of a read-in-order series that they
  finished as another work ("Midnight Riot" for "Rivers of London", `series.place.same_volume_read`, GH #413) is a
  second copy of that work, so it is never offered again: the re-read is the work they finished;
- it is further on in a series than their next volume (`series/place.py`). That next volume is a good match
  only if it is one by itself, and is then found by itself. If it merely shares something with the idea, it is
  named among the nearest, with the volume it stands in for: a heist in the fifteenth volume does not make the
  first one a heist.

One book stored twice is one book: the best copy is returned, and what leaves out one copy leaves out the other. A
copy that the reader has read or that is held back counts wherever it is in the catalog, not only among the books that
share something with the idea. Two copies are told by the lookup's rule, series links included (GH #378): "Hollow Tide
(Marrow Coast, #2)" is no copy of the bare "Hollow Tide" that is linked as volume 1 (`_Volumes`).

`check_books` holds the books of another search against the same rules: the web's, once they are in the catalog
(`check_find`, `ideas/finds.py`), where a book the reader has read is out however long ago, and today's search of the
catalog when there are no ideas (`ideas/cycle.py`).

A **re-read** is a good match that the reader finished at least five years ago and did not rate low. It is
marked, counts as no match for a new book, and is kept apart: how many of them a set may hold is for the caller,
who sees the set.

Read-only, and no model or embedding call, so a session may stay open for it. All three ideas are answered in
one pass of eleven statements, or twelve when a story element is asked for or to be avoided, however many books
they find; one more short statement, for series links, whenever a title with a series label has a bare namesake among
them. It needs the two series tables, so no tool that can run before migration f2a3b4c5d6e7 may import it.

Residuals:
- Two ideas can find the same book, and two copies of it. The caller picks.
- A second copy whose author is spelled in another way is known only when it was read, and by its whole title
  (`pitches.latest_completions`).
- A second copy that was neither read nor held back is known only among the books that share something with the idea.
- The styles that today's search leaves out (`exclude_styles`) are not read: a refused style is handed on.
- `CHECKED` books of an idea are looked at for a series and a second copy: a match behind them is not seen.
- A book whose series nobody linked counts as in none.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from typing import Literal, NamedTuple
from uuid import UUID

from sqlalchemy import Select, func, or_, select, true
from sqlalchemy.orm import Session, aliased, joinedload, selectinload

from agentic_librarian.core import turn_context
from agentic_librarian.db.models import (
    TROPE_APPROVED,
    Edition,
    ReadingHistory,
    Trope,
    Work,
    WorkContributor,
    WorkTrope,
)
from agentic_librarian.enrichment.two_phase import (
    _author_key,
    _same_title,
    _title_keys,
    _TitleKeys,
    another_volume_by_links,
)
from agentic_librarian.ideas.answer import NEW_FOR_YEARS, Brainstorm, Idea
from agentic_librarian.ideas.match import MATCHES_NEEDED, Likeness, best_first, nearest_first
from agentic_librarian.ideas.names import CatalogNames
from agentic_librarian.ideas.phrases import (
    Kind,
    Reading,
    Tags,
    ToCheck,
    own_names_show_what_is_refused,
    read_kind,
    read_request,
)
from agentic_librarian.mcp.server import tool_trope_names
from agentic_librarian.pitches import service as pitches
from agentic_librarian.reader_profile.ranking import Book as ReadBook
from agentic_librarian.reader_profile.ranking import baseline, collapse_reads, is_rated_low
from agentic_librarian.reader_profile.reads import history_select
from agentic_librarian.series.display import LinkRow, read_links
from agentic_librarian.series.place import SeriesPlace, read_places, refusing, same_volume_read
from agentic_librarian.series.service import AUTHOR_ROLE

# The owner, 2026-12-28: a book may be offered again five years after it was finished.
REREAD_YEARS = 5.0

GOOD_PER_IDEA = 5
NEAREST_PER_IDEA = 3
# How many of an idea's good matches, and of the nearest others, are looked at for a series and a second copy.
CHECKED = 40
CHECKED_NEAREST = 10

_NEW = "a new book"

WhyNot = Literal["held_back", "already_read", "to_avoid", "not_as_asked", "not_new", "another_kind", "later_volume"]


# --- what a search answers ---------------------------------------------------------------------------------------


@dataclass(frozen=True)
class FoundBook:
    """A catalog book found for an idea.

    Attributes:
        work_id: The book.
        title: Its title in the catalog.
        authors: Its authors.
        genres: Its genres.
        description: Its description; empty when there is none.
        tropes: Its top story elements, as the other tools name them, for a pick's `because_tropes`.
        shares: The idea's story elements that it carries: why it was found. One that a fifth of all books
            carry is not among them.
        of_kind: True when its genres say that it is of the idea's kind, None when they do not tell, or only half
            of it ("Fantasy", for "epic fantasy").
        not_known: What the reader asked for and is not known of this book, as `ToCheck.said` has it, or "a novel",
            "a true story", "a new book". Empty on a good match.
        re_read: Whether the reader has read it.
        last_read: When they last finished it.
        rating: Their rating of it.
        stands_in_for: Of a book named because it is the reader's next volume: the title of the later volume
            that matched the idea.
        year: The year it was first published.
        place: Its place in its smallest series, for this reader; None when nobody has linked it to one.
    """

    work_id: UUID
    title: str
    authors: tuple[str, ...]
    genres: tuple[str, ...]
    description: str = field(repr=False)
    tropes: tuple[str, ...]
    shares: tuple[str, ...]
    of_kind: bool | None
    not_known: tuple[str, ...] = ()
    re_read: bool = False
    last_read: date | None = None
    rating: int | None = None
    stands_in_for: str | None = None
    year: int | None = None
    place: SeriesPlace | None = field(default=None, repr=False)


@dataclass(frozen=True)
class IdeaResult:
    """What the catalog holds for one idea.

    Attributes:
        idea: The idea.
        good: The good matches that are new to the reader, best first, at most `GOOD_PER_IDEA`.
        good_count: How many there are in all, among those looked at. One book stored twice counts once.
        re_reads: Good matches the reader finished long enough ago, best first. They do not count.
        nearest: When the idea is not met, the nearest other books. They are NO match for it, and what is not known
            of them stands with each.
        unknown_tropes: The idea's story elements that the catalog has no name for.
        left_out: How many books that share enough with the idea were left out, by reason.
    """

    idea: Idea
    good: tuple[FoundBook, ...] = ()
    good_count: int = 0
    re_reads: tuple[FoundBook, ...] = ()
    nearest: tuple[FoundBook, ...] = ()
    unknown_tropes: tuple[str, ...] = ()
    left_out: Mapping[WhyNot, int] = field(default_factory=dict)

    @property
    def met(self) -> bool:
        """Whether there are enough good matches to choose from. If not, the nearest books are named. It says
        nothing about the web: for 5 of 16 ideas of the trial that were met, no book that was judged fitted."""
        return self.good_count >= MATCHES_NEEDED


@dataclass(frozen=True)
class CatalogAnswer:
    """What the catalog holds for a request.

    Attributes:
        ideas: One result per idea, in the Analyst's order.
        to_check: Everything the reader asked for and refused, for whoever ranks the books. What is refused is
            always here, also when books were left out for it.
    """

    ideas: tuple[IdeaResult, ...]
    to_check: tuple[ToCheck, ...]


# --- the statements ----------------------------------------------------------------------------------------------


def _carriers(trope_ids: Collection[UUID]) -> Select:
    """The works that carry any of these story elements. Only a justified link counts (`names.tropes_select`)."""
    link = aliased(WorkTrope)  # its own, inside statements that read the links as well
    return select(link.work_id).where(link.trope_id.in_(sorted(trope_ids)), link.justification.is_not(None))


def likeness_select(trope_ids: Collection[UUID], measured: Collection[UUID]) -> Select:
    """(work id, one of ``measured``, distance to the nearest story element the work carries, whether it
    carries that very one), for every work that carries one of ``trope_ids``.

    Each pair of story elements is measured once (MATERIALIZED), not once per book.
    """
    wanted = select(Trope.id, Trope.embedding).where(Trope.id.in_(sorted(measured))).cte("wanted")
    apart = (
        select(
            wanted.c.id.label("wanted_id"),
            Trope.id.label("trope_id"),
            Trope.embedding.cosine_distance(wanted.c.embedding).label("distance"),
        )
        .select_from(Trope)
        .join(wanted, true())
        .where(Trope.status == TROPE_APPROVED)
        .cte("apart")
        .prefix_with("MATERIALIZED", dialect="postgresql")
    )
    return (
        select(
            WorkTrope.work_id,
            apart.c.wanted_id,
            func.min(apart.c.distance).label("distance"),
            func.bool_or(WorkTrope.trope_id == apart.c.wanted_id).label("carries"),
        )
        .select_from(WorkTrope)
        .join(apart, apart.c.trope_id == WorkTrope.trope_id)
        .where(WorkTrope.justification.is_not(None), WorkTrope.work_id.in_(_carriers(trope_ids)))
        .group_by(WorkTrope.work_id, apart.c.wanted_id)
    )


def facts_select(trope_ids: Collection[UUID]) -> Select:
    """(work id, title, authors, genres, moods, year) of the works that `likeness_select` measures."""
    authors = pitches._author_names(Work)
    return select(Work.id, Work.title, authors, Work.genres, Work.moods, Work.original_publication_year).where(
        Work.id.in_(_carriers(trope_ids))
    )


def asked_tropes_select(trope_ids: Collection[UUID], asked: Collection[UUID]) -> Select:
    """(work id, story element): which of those works carry one that is asked for or to be avoided."""
    return select(WorkTrope.work_id, WorkTrope.trope_id).where(
        WorkTrope.trope_id.in_(sorted(asked)),
        WorkTrope.justification.is_not(None),
        WorkTrope.work_id.in_(_carriers(trope_ids)),
    )


def readers_books_select(user_id: UUID, work_ids: Collection[UUID], held: Collection[UUID]) -> Select:
    """(work id, title, authors, last finished) of the books this reader has read, or that are held back from them,
    by an author of any of these works. Among them are the copies that the catalog holds of one of them."""
    finished = (
        select(Edition.work_id, func.max(ReadingHistory.date_completed).label("last"))
        .join(ReadingHistory, ReadingHistory.edition_id == Edition.id)
        .where(ReadingHistory.user_id == user_id)
        .group_by(Edition.work_id)
        .subquery()
    )
    theirs, asked = aliased(WorkContributor), aliased(WorkContributor)
    by_them = select(asked.author_id).where(asked.work_id.in_(sorted(work_ids)), asked.role == AUTHOR_ROLE)
    return (
        select(Work.id, Work.title, pitches._author_names(Work), finished.c.last)
        .outerjoin(finished, finished.c.work_id == Work.id)
        .where(
            Work.id.in_(select(theirs.work_id).where(theirs.author_id.in_(by_them))),
            or_(finished.c.last.is_not(None), Work.id.in_(sorted(held))),
        )
    )


# --- the search --------------------------------------------------------------------------------------------------


def search_for_ideas(
    session: Session,
    *,
    user_id: UUID,
    brainstorm: Brainstorm,
    names: CatalogNames,
    today: date | None = None,
    reread_years: float = REREAD_YEARS,
) -> CatalogAnswer:
    """What the catalog holds for each idea, for one reader.

    Args:
        session: An open session. Nothing is written.
        user_id: The reader.
        brainstorm: The Analyst's answer.
        names: The catalog's names (`names.for_turn`).
        today: The reader's date; the running turn's when omitted.
        reread_years: How long ago a book must have been finished to be offered again.

    Returns:
        One result per idea, in the Analyst's order. An idea with no story element that the catalog has a name
        for, or only such as say little, is not met, and nothing is near it.
    """
    reading = read_request(brainstorm.asked_for, brainstorm.avoid, names.dictionary)
    to_check = (*reading.to_check, *([ToCheck(_NEW, False, "all")] if brainstorm.recent else []))
    wanted = [_Wanted.of(idea, names) for idea in brainstorm.ideas]
    looked_for = {trope_id for want in wanted for trope_id in want.telling}
    if not looked_for:
        return CatalogAnswer(tuple(_result(want, _Chosen(), {}, {}, {}, {}) for want in wanted), to_check)

    carried: dict[UUID, set[UUID]] = defaultdict(set)
    distances: dict[UUID, dict[UUID, float | None]] = defaultdict(dict)
    measured = {trope_id for want in wanted for trope_id in want.tropes}
    for work_id, trope_id, distance, carries in session.execute(likeness_select(looked_for, measured)):
        distances[work_id][trope_id] = distance
        if carries:
            carried[work_id].add(trope_id)
    facts = _read_facts(session, looked_for, reading)
    shelf = _Shelf.read_from(session, user_id, today or turn_context.get_today(), reread_years)

    why_not = {
        work_id: reason
        for work_id, book in facts.items()
        if (reason := shelf.why_not(work_id) or _unsuitable(book, reading, brainstorm.recent, shelf.today))
    }
    compared = [
        [
            Likeness(
                work_id=work_id,
                shared=shared,
                distances={trope_id: distances[work_id].get(trope_id) for trope_id in want.tropes},
                kind=want.kind.of(book.tags.genres),
                not_known=reading.not_known_of(book.tags)
                + ((_NEW,) if brainstorm.recent and book.year is None else ()),
            )
            for work_id, book in facts.items()
            if (shared := want.telling.intersection(carried.get(work_id, ())))
        ]
        for want in wanted
    ]
    checked = {like.work_id for likes in compared for like in _to_check(likes, why_not)}
    in_series, twins, volumes = _look_closer(session, user_id, checked, facts, shelf, reading, why_not)

    chosen = [
        _choose(likes, checked, why_not, twins, shelf.may_reread, _ahead(in_series), facts, volumes)
        for likes in compared
    ]
    books = _load(session, {like.work_id for lists in chosen for like in lists.all()})
    results = [
        _result(want, lists, books, facts, shelf.may_reread, in_series)
        for want, lists in zip(wanted, chosen, strict=True)
    ]
    return CatalogAnswer(tuple(results), to_check)


def check_find(
    session: Session,
    *,
    user_id: UUID,
    work_id: UUID,
    idea: Idea,
    brainstorm: Brainstorm,
    names: CatalogNames,
    today: date | None = None,
    year: int | None = None,
) -> FoundBook | WhyNot | None:
    """A book that the web found for an idea, held against what leaves a book out of the search (`check_books`).

    Args:
        session: An open session. Nothing is written.
        user_id: The reader.
        work_id: The book, in the catalog.
        idea: The idea it was found for.
        brainstorm: The Analyst's answer.
        names: The catalog's names.
        today: The reader's date; the running turn's when omitted.
        year: The year the web gives it, for a book whose year the catalog does not know.

    Returns:
        The book when it may be offered as new; why not, when it may not. None: it is not there any more. A book
        that shares nothing with the idea may be offered: the web was asked for the idea, and a new book has no
        story elements yet.
    """
    checked = check_books(
        session,
        user_id=user_id,
        work_ids=[work_id],
        brainstorm=brainstorm,
        names=names,
        today=today,
        idea=idea,
        years={work_id: year},
    )
    return checked.get(work_id)


def check_books(
    session: Session,
    *,
    user_id: UUID,
    work_ids: Sequence[UUID],
    brainstorm: Brainstorm,
    names: CatalogNames,
    today: date | None = None,
    idea: Idea | None = None,
    reread_years: float | None = None,
    years: Mapping[UUID, int | None] | None = None,
) -> dict[UUID, FoundBook | WhyNot]:
    """Books that another search found, held against what leaves a book out of this one. Nine statements for any
    number of them, and one more when a title with a series label has a bare namesake among them and the reader's.

    Args:
        session: An open session. Nothing is written.
        user_id: The reader.
        work_ids: The books.
        brainstorm: What the reader asked for and refuses (`answer.without_ideas` when there is no idea).
        names: The catalog's names.
        today: The reader's date; the running turn's when omitted.
        idea: The idea they were found for, if any.
        reread_years: How long ago a book must have been finished to be offered again. None: none is.
        years: The year of a book, where the catalog may not know it.

    Returns:
        Each book in the order asked, or why it may not be offered; one that is not there any more is absent.
    """
    today = today or turn_context.get_today()
    works = _load(session, set(work_ids))
    reading = read_request(brainstorm.asked_for, brainstorm.avoid, names.dictionary)
    shelf = _Shelf.read_from(session, user_id, today, REREAD_YEARS if reread_years is None else reread_years)
    if reread_years is None:
        shelf = shelf.without_re_reads()
    facts: dict[UUID, _Facts] = {}
    why_not: dict[UUID, WhyNot] = {}
    for work_id, work in works.items():
        # Approved tropes only, as every reader of a trope: a removed one must not refuse a book (GH #377).
        links = {
            link.trope.name: link.trope_id
            for link in work.tropes
            if link.justification is not None and link.trope.status == TROPE_APPROVED
        }
        book = facts[work_id] = _Facts(
            work.title,
            frozenset(_author_key(c.author.name) for c in work.contributors if c.role == AUTHOR_ROLE),
            Tags(_tags(work.genres), _tags(work.moods), frozenset(links.values())),
            work.original_publication_year or (years or {}).get(work_id),
        )
        if reason := shelf.why_not(work_id) or unsuitable(
            brainstorm,
            names,
            today=today,
            genres=book.tags.genres,
            moods=book.tags.moods,
            tropes=links,
            year=book.year,
        ):
            why_not[work_id] = reason
    left = facts.keys() - why_not.keys()
    in_series = _look_closer(session, user_id, left, facts, shelf, reading, why_not)[0] if left else {}

    want = _Wanted.of(idea, names) if idea else None

    def found(work_id: UUID) -> FoundBook:
        tags, year = facts[work_id].tags, facts[work_id].year
        like = Likeness(
            work_id=work_id,
            shared=want.telling.intersection(tags.tropes) if want else frozenset(),
            distances={},
            kind=want.kind.of(tags.genres) if want else "unknown",
            not_known=reading.not_known_of(tags) + ((_NEW,) if brainstorm.recent and year is None else ()),
        )
        last = shelf.may_reread.get(work_id)
        return replace(
            _as_found(like, works[work_id], want.tropes if want else {}, in_series),
            year=year,
            re_read=last is not None,
            last_read=last.finished if last else None,
            rating=last.rating if last else None,
        )

    return {work_id: why_not.get(work_id) or found(work_id) for work_id in dict.fromkeys(work_ids) if work_id in works}


def unsuitable(
    brainstorm: Brainstorm,
    names: CatalogNames,
    *,
    today: date,
    genres: Iterable[object] | None,
    moods: Iterable[object] | None,
    tropes: Mapping[str, UUID] | None = None,
    year: int | None = None,
) -> WhyNot | None:
    """Why the request leaves out a book that the search did not find: also one that is not stored yet, from what
    the book sources say of it. Its own names count as well as the catalog's (`own_names_show_what_is_refused`)."""
    tropes = tropes or {}
    tags = Tags(_tags(genres), _tags(moods), frozenset(tropes.values()))
    refused = own_names_show_what_is_refused(
        brainstorm.asked_for, brainstorm.avoid, tags.genres, tags.moods, tropes, catalog=names.dictionary
    )
    if refused:
        return "to_avoid"
    reading = read_request(brainstorm.asked_for, brainstorm.avoid, names.dictionary)
    return _unsuitable(_Facts("", frozenset(), tags, year), reading, brainstorm.recent, today)


@dataclass(frozen=True)
class _Wanted:
    """One idea in the catalog's terms.

    Attributes:
        idea: The idea.
        tropes: Its story elements that the catalog has a name for: the stored name by id.
        telling: Those of them that say something when shared.
        unknown: Those the catalog has no name for.
        kind: Its kind, in the catalog's genres.
    """

    idea: Idea
    tropes: Mapping[UUID, str]
    telling: frozenset[UUID]
    unknown: tuple[str, ...]
    kind: Kind

    @classmethod
    def of(cls, idea: Idea, names: CatalogNames) -> _Wanted:
        found = {name: names.trope(name) for name in idea.tropes}
        tropes = {trope_id: stored for stored, trope_id in filter(None, found.values())}
        return cls(
            idea=idea,
            tropes=tropes,
            telling=frozenset(trope_id for trope_id, stored in tropes.items() if not names.says_little(stored)),
            unknown=tuple(name for name, trope in found.items() if trope is None),
            kind=read_kind(idea.kind, names.dictionary),
        )


class _Facts(NamedTuple):
    """What the rules need to know of a book."""

    title: str
    authors: frozenset[str]  # as the catalog's own rule compares them
    tags: Tags
    year: int | None


def _read_facts(session: Session, trope_ids: Collection[UUID], reading: Reading) -> dict[UUID, _Facts]:
    asked: dict[UUID, set[UUID]] = defaultdict(set)
    if reading.tropes():
        for work_id, trope_id in session.execute(asked_tropes_select(trope_ids, reading.tropes())):
            asked[work_id].add(trope_id)
    return {
        work_id: _Facts(
            title,
            frozenset(map(_author_key, by or ())),
            Tags(_tags(genres), _tags(moods), frozenset(asked.get(work_id, ()))),
            year,
        )
        for work_id, title, by, genres, moods, year in session.execute(facts_select(trope_ids))
    }


def _tags(values: Iterable[object] | None) -> frozenset[str]:
    return frozenset(value for value in values or () if isinstance(value, str))


def _unsuitable(book: _Facts, reading: Reading, recent: bool, today: date) -> WhyNot | None:
    """Why the request itself leaves a book out."""
    if reading.has_what_is_refused(book.tags):
        return "to_avoid"
    if reading.contradicts(book.tags):
        return "not_as_asked"
    if recent and book.year is not None and book.year < today.year - NEW_FOR_YEARS:
        return "not_new"
    return None


@dataclass(frozen=True)
class _Shelf:
    """The reader's side: what they have read and what is held back.

    Attributes:
        today: The reader's date.
        years: How long ago a book must have been finished to be offered again.
        read: Every book they have finished.
        may_reread: Those they may be offered again.
        held: The books held back from every search.
    """

    today: date
    years: float
    read: Mapping[UUID, ReadBook]
    may_reread: Mapping[UUID, ReadBook]
    held: Collection[UUID]

    @classmethod
    def read_from(cls, session: Session, user_id: UUID, today: date, years: float) -> _Shelf:
        read = collapse_reads(tuple(row) for row in session.execute(history_select(user_id)))
        usual = baseline(read)
        may_reread = {
            work_id: book
            for work_id, book in read.items()
            if _years_since(book.finished, today) >= years and not is_rated_low(book.rating, usual)
        }
        return cls(today, years, read, may_reread, pitches.excluded_work_ids(session, user_id=user_id))

    def without_re_reads(self) -> _Shelf:
        """The same shelf for a search that offers no book twice."""
        return replace(self, may_reread={})

    def why_not(self, work_id: UUID) -> WhyNot | None:
        """Why the reader's side leaves a book out, by its own record alone."""
        if work_id in self.held:
            return "held_back"
        return "already_read" if work_id in self.read and work_id not in self.may_reread else None

    def rules_out(self, work_id: UUID, last_finish: date) -> bool:
        """Whether the last finish of ANY copy of a book rules it out. One read only in another copy is not
        offered again: its rating stands with that copy."""
        return work_id not in self.may_reread or _years_since(last_finish, self.today) < self.years


def _years_since(finished: date, today: date) -> float:
    return (today - finished).days / 365.25


def _to_check(likes: Sequence[Likeness], why_not: Mapping[UUID, WhyNot]) -> list[Likeness]:
    """The books worth a closer look: an idea's best matches, and the nearest others."""
    left = [like for like in likes if like.work_id not in why_not]
    return [*best_first(like for like in left if like.is_good)[:CHECKED], *nearest_first(left)[:CHECKED_NEAREST]]


def _look_closer(
    session: Session,
    user_id: UUID,
    checked: Collection[UUID],
    facts: Mapping[UUID, _Facts],
    shelf: _Shelf,
    reading: Reading,
    why_not: dict[UUID, WhyNot],
) -> tuple[Mapping[UUID, tuple[SeriesPlace, ...]], Collection[UUID], _Volumes]:
    """Add to ``why_not`` what only a closer look shows: a place in a series, another copy read or held back.

    Returns:
        The places of the ``checked`` books in their series; those of them that are out only as second copies of a
        book that may be offered again, which they must not take with them; and what tells two volumes of one title
        apart, for whatever compares these books after.
    """
    places = read_places(session, user_id=user_id, work_ids=checked)
    ahead = _ahead(places)
    # The volume to read first is held against the same rules, another copy included.
    following = {place.next.work_id for place in ahead.values() if place.next and place.next.work_id in facts}
    look_at = {*checked, *following} - why_not.keys()
    # GH #413: a book at a volume the reader finished as another work is a second copy of that work, under its date.
    read_as = {
        work_id: [read.work_id for read in place.finished_here]
        for work_id in look_at
        if (place := same_volume_read(places.get(work_id, ()))) is not None
    }
    also_ask = {other for others in read_as.values() for other in others}
    finished = pitches.latest_completions(session, user_id, sorted(look_at | also_ask))
    theirs = list(session.execute(readers_books_select(user_id, look_at, shelf.held))) if look_at else []
    titles = {work_id: book.title for work_id, book in facts.items()} | {row[0]: row[1] for row in theirs}
    volumes = _Volumes.read(session, titles)
    copies = _other_copies(theirs, look_at, facts, shelf, volumes)
    for work_id in look_at:
        at_same_place = (finished.get(other) for other in read_as.get(work_id, ()))
        ends = [last for last in (finished.get(work_id), copies.last_finished.get(work_id), *at_same_place) if last]
        if work_id in copies.held:
            why_not[work_id] = "held_back"
        elif ends and shelf.rules_out(work_id, max(ends)):
            why_not[work_id] = "already_read"
        elif reading.standalone and work_id in places:
            why_not[work_id] = "not_as_asked"
        elif work_id in ahead:
            why_not[work_id] = "later_volume"
    return places, copies.may_reread, volumes


def _ahead(places: Mapping[UUID, tuple[SeriesPlace, ...]]) -> dict[UUID, SeriesPlace]:
    """The later volumes among these books, each with the place that holds it back."""
    return {work_id: place for work_id, its in places.items() if (place := refusing(its)) is not None}


class _Copies(NamedTuple):
    """What the reader's side says of the OTHER copies that the catalog holds of some books."""

    held: Collection[UUID] = ()
    may_reread: Collection[UUID] = ()
    last_finished: Mapping[UUID, date] = {}


class _Volumes:
    """What tells two works of one title apart that the title rule takes for copies: "Hollow Tide (Marrow Coast, #2)"
    beside the bare "Hollow Tide" that is linked as volume 1 (GH #378). The lookup's own rule, by the bare one's series
    links (`two_phase.another_volume_by_links`, ADR-129); a book whose links say nothing stays a copy, as there.
    """

    def __init__(self, keys: Mapping[UUID, _TitleKeys], links: Mapping[UUID, Sequence[LinkRow]]) -> None:
        self._keys = keys
        self._links = links

    @classmethod
    def read(cls, session: Session, titles: Mapping[UUID, str]) -> _Volumes:
        """The links of every bare title among these that a title with a series label could be another volume of: one
        short statement whenever there is such a title, none when there is not."""
        keys = {work_id: _title_keys(title) for work_id, title in titles.items()}
        bare: dict[str, set[UUID]] = defaultdict(set)
        for work_id, its in keys.items():
            if its.unlabelled is None:
                bare[its.full].add(work_id)
        in_doubt = {
            work_id
            for its in keys.values()
            if its.unlabelled is not None
            for form in (its.unlabelled, its.plain_unlabelled)
            for work_id in bare.get(form or "", ())
        }
        return cls(keys, read_links(session, in_doubt) if in_doubt else {})

    def keys(self, work_id: UUID) -> _TitleKeys:
        """What the title of one of these books is compared on."""
        return self._keys[work_id]

    def apart(self, one: UUID, other: UUID) -> bool:
        """Whether two books of one title are two volumes all the same."""
        return another_volume_by_links(
            self._keys[one], self._keys[other], self._links.get(one, ()), self._links.get(other, ())
        )


def _other_copies(
    theirs: Iterable[Sequence],
    look_at: Collection[UUID],
    facts: Mapping[UUID, _Facts],
    shelf: _Shelf,
    volumes: _Volumes,
) -> _Copies:
    """Which of these books have another copy that is held back or was read, by the rule that tells two copies.

    Args:
        theirs: The rows of `readers_books_select` for these books.
        look_at: The books.
        facts: What is known of them.
        shelf: The reader's side.
        volumes: What tells two volumes of one title apart.
    """
    held: set[UUID] = set()
    may_reread: set[UUID] = set()
    last_finished: dict[UUID, date] = {}
    for copy_id, _title, by, last in theirs:
        authors, keys = frozenset(map(_author_key, by or ())), volumes.keys(copy_id)
        for work_id in look_at:
            book = facts[work_id]
            if work_id == copy_id or not book.authors & authors or not _same_title(volumes.keys(work_id), keys):
                continue
            if volumes.apart(work_id, copy_id):
                continue
            if copy_id in shelf.held:
                held.add(work_id)
            if copy_id in shelf.may_reread:
                may_reread.add(work_id)
            if last is not None:
                last_finished[work_id] = max(last, last_finished.get(work_id, last))
    return _Copies(held, may_reread, last_finished)


class _Chosen(NamedTuple):
    """The books of one idea's result, before they are loaded."""

    good: Sequence[Likeness] = ()
    re_reads: Sequence[Likeness] = ()
    nearest: Sequence[Likeness] = ()
    # {the reader's next volume: the later volume it stands in for}
    stands_in: Mapping[UUID, UUID] = {}
    left_out: Mapping[WhyNot, int] = {}

    def all(self) -> list[Likeness]:
        return [*self.good[:GOOD_PER_IDEA], *self.re_reads[:GOOD_PER_IDEA], *self.nearest]


def _choose(
    likes: Sequence[Likeness],
    checked: Collection[UUID],
    why_not: Mapping[UUID, WhyNot],
    twins: Collection[UUID],
    may_reread: Collection[UUID],
    ahead: Mapping[UUID, SeriesPlace],
    facts: Mapping[UUID, _Facts],
    volumes: _Volumes,
) -> _Chosen:
    out = [like for like in likes if like.work_id in why_not and like.work_id not in twins]
    looked_at = [like for like in likes if like.work_id in checked and like.work_id not in why_not]
    by_id = {like.work_id: like for like in likes}
    stands_in = _next_volumes(by_id, why_not, ahead)
    ranked = [
        *best_first(like for like in looked_at if like.is_good),
        *(by_id[work_id] for work_id in stands_in),
        *(like for like in nearest_first(looked_at) if like.work_id not in stands_in),
    ]
    # Those read long ago first: their second copies are neither new nor near.
    ranked.sort(key=lambda like: like.work_id not in may_reread)
    left = _one_of_each(ranked, out, facts, volumes)
    good = [like for like in left if like.is_good and like.work_id not in may_reread]
    re_reads = [like for like in left if like.is_good and like.work_id in may_reread]
    near = [like for like in left if not like.is_good and like.work_id not in may_reread]
    left_out = Counter(
        why_not.get(like.work_id, "another_kind")
        for like in likes
        if like.shares_enough and (like.work_id in why_not or like.kind == "other")
    )
    nearest = near[:NEAREST_PER_IDEA] if len(good) < MATCHES_NEEDED else []
    return _Chosen(good, re_reads, nearest, stands_in, left_out)


def _next_volumes(
    by_id: Mapping[UUID, Likeness], why_not: Mapping[UUID, WhyNot], ahead: Mapping[UUID, SeriesPlace]
) -> dict[UUID, UUID]:
    """{the volume to read first: the matching later volume it may be named for}, best match first."""
    stands_in: dict[UUID, UUID] = {}
    for later in best_first(
        like for like in by_id.values() if like.is_good and why_not.get(like.work_id) == "later_volume"
    ):
        following = ahead[later.work_id].next
        like = by_id.get(following.work_id) if following and not following.held_back else None
        if like and like.kind != "other" and not like.is_good and like.work_id not in why_not:
            stands_in.setdefault(like.work_id, later.work_id)
    return stands_in


def _one_of_each(
    likes: Iterable[Likeness], out: Sequence[Likeness], facts: Mapping[UUID, _Facts], volumes: _Volumes
) -> list[Likeness]:
    """The first copy of each book, and none of a book that is ``out``. The catalog holds some twice ("Fourth Wing",
    "Fourth Wing (The Empyrean, #1)"), and they are told by the rule that finds a book asked for by title and author
    (`two_phase`, GH #285), series links included (GH #378). Those left out can be thousands, so they are not compared
    with each other."""
    kept: list[Likeness] = []
    for like in likes:
        book = facts[like.work_id]
        by_the_same = (other for other in (*out, *kept) if book.authors & facts[other.work_id].authors)
        if not any(
            _same_title(volumes.keys(like.work_id), volumes.keys(other.work_id))
            and not volumes.apart(like.work_id, other.work_id)
            for other in by_the_same
        ):
            kept.append(like)
    return kept


def _load(session: Session, work_ids: Collection[UUID]) -> dict[UUID, Work]:
    """The chosen books with their authors and story elements."""
    if not work_ids:
        return {}
    works = session.scalars(
        select(Work)
        .options(
            joinedload(Work.contributors).joinedload(WorkContributor.author),
            selectinload(Work.tropes).joinedload(WorkTrope.trope),
        )
        .where(Work.id.in_(sorted(work_ids)))
    ).unique()
    return {work.id: work for work in works}


def _result(
    want: _Wanted,
    chosen: _Chosen,
    books: Mapping[UUID, Work],
    facts: Mapping[UUID, _Facts],
    may_reread: Mapping[UUID, ReadBook],
    in_series: Mapping[UUID, tuple[SeriesPlace, ...]],
) -> IdeaResult:
    def found(likes: Sequence[Likeness]) -> tuple[FoundBook, ...]:
        # A book deleted since it was found is passed over.
        return tuple(as_found(like, books[like.work_id]) for like in likes if like.work_id in books)

    def as_found(like: Likeness, work: Work) -> FoundBook:
        last = may_reread.get(like.work_id)
        later = chosen.stands_in.get(like.work_id)
        return replace(
            _as_found(like, work, want.tropes, in_series),
            re_read=last is not None,
            last_read=last.finished if last else None,
            rating=last.rating if last else None,
            stands_in_for=facts[later].title if later else None,
        )

    return IdeaResult(
        idea=want.idea,
        good=found(chosen.good[:GOOD_PER_IDEA]),
        good_count=len(chosen.good),
        re_reads=found(chosen.re_reads[:GOOD_PER_IDEA]),
        nearest=found(chosen.nearest),
        unknown_tropes=want.unknown,
        left_out=dict(chosen.left_out),
    )


def _as_found(
    like: Likeness, work: Work, wanted: Mapping[UUID, str], in_series: Mapping[UUID, tuple[SeriesPlace, ...]]
) -> FoundBook:
    """A book as it is answered, without the reader's side of it. ``wanted`` names the idea's story elements."""
    return FoundBook(
        work_id=work.id,
        title=work.title,
        authors=tuple(c.author.name for c in work.contributors if c.role == AUTHOR_ROLE),
        genres=tuple(work.genres or ()),
        description=work.description or "",
        tropes=tuple(tool_trope_names(work)),
        shares=tuple(name for trope_id, name in wanted.items() if trope_id in like.shared),
        of_kind=True if like.kind == "same" else None,
        not_known=like.not_known,
        year=work.original_publication_year,
        place=next(iter(in_series.get(like.work_id, ())), None),
    )
