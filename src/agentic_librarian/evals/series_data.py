"""Whether an eval template can tell a later volume from another, and whether its series data is right (GH #300).

``run_suite`` asks the first (``template_counts``) before a run about the order of series. ``librarian-eval db
series`` shows the second, free and before any run: every volume of the list made by hand
(``evals/known_series.py``) that the catalog holds, against the place the catalog gives it. A volume with no
link is the fault to look for: a reader who finished it is taken to be behind it, so the rule refuses their
right next book, and it is never refused itself.

Reads only, by named columns, and never a reader's row. A template is at the revision it was restored with,
so one from before the series tables (migration e1f2a3b4c5d6) has none; both reads allow for that.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from agentic_librarian.db.models import Author, Series, Work, WorkContributor, WorkSeries
from agentic_librarian.evals.records import AUTHOR_ROLE
from agentic_librarian.evals.scorers import volume_numbers


@dataclass(frozen=True)
class HeldBook:
    """A catalog book by the author of a known series.

    Attributes:
        title: Its stored title.
        authors: Its authors.
        links: Its series, each as (name, order matters, place, last place).
    """

    title: str
    authors: tuple[str, ...]
    links: tuple[tuple[str, bool, float | None, float | None], ...]


def has_series_tables(session: Session) -> bool:
    """Whether the database has the series tables at all."""
    return session.execute(select(func.to_regclass("public.work_series"))).scalar() is not None


def template_counts(session: Session) -> tuple[int, int]:
    """(links of books to series, series whose order somebody decided); (0, 0) without the tables."""
    if not has_series_tables(session):
        return 0, 0
    links = session.execute(select(func.count()).select_from(WorkSeries)).scalar_one()
    decided = session.execute(select(func.count(Series.id)).where(Series.order_decided_by.is_not(None))).scalar_one()
    return links, decided


def read_held_books(session: Session) -> list[HeldBook]:
    """Every catalog book by an author of a known series, with its links; the tables must exist."""
    from agentic_librarian.evals.known_series import KNOWN_SERIES, same_name

    names = {same_name(series.author) for series in KNOWN_SERIES}
    authors: dict[UUID, list[str]] = {}
    titles: dict[UUID, str] = {}
    for work_id, title, name in session.execute(
        select(Work.id, Work.title, Author.name)
        .join(WorkContributor, WorkContributor.work_id == Work.id)
        .join(Author, Author.id == WorkContributor.author_id)
        .where(WorkContributor.role == AUTHOR_ROLE)
        .order_by(Work.title, Work.id, Author.name)
    ):
        if same_name(name) in names:
            titles[work_id] = title
            authors.setdefault(work_id, []).append(name)
    links: dict[UUID, list[tuple[str, bool, float | None, float | None]]] = {}
    for work_id, name, order_matters, first, last in session.execute(
        select(WorkSeries.work_id, Series.name, Series.order_matters, WorkSeries.position, WorkSeries.position_end)
        .join(Series, Series.id == WorkSeries.series_id)
        .where(WorkSeries.work_id.in_(list(titles)), Series.not_a_series_at.is_(None))
        .order_by(Series.name, WorkSeries.position)
    ):
        places = (None if first is None else float(first), None if last is None else float(last))
        links.setdefault(work_id, []).append((name, order_matters, *places))
    return [
        HeldBook(title, tuple(authors[work_id]), tuple(links.get(work_id, ()))) for work_id, title in titles.items()
    ]


def _shown(link: tuple[str, bool, float | None, float | None]) -> str:
    name, order_matters, first, last = link
    place = "no place" if first is None else f"{first:g}" if last is None else f"{first:g}-{last:g}"
    return f"{ascii(name)} {place}{'' if order_matters else ' (order does not matter)'}"


def check_lines(books: Iterable[HeldBook]) -> tuple[list[str], bool]:
    """The volumes of the known series in the catalog, against the place the catalog gives each.

    Args:
        books: The catalog's books by those series' authors.

    Returns:
        The lines to print, and False when a volume is not linked at its place in a series whose order
        matters, or when the catalog holds none. Such a line starts with ``PROBLEM``.
    """
    from agentic_librarian.evals.known_series import place_by_hand

    held: list[tuple[str, int, HeldBook]] = []
    for book in books:
        known = place_by_hand(book.title, book.authors)
        if known is not None:
            held.append((known[0].name, known[1], book))
    if not held:
        return ["PROBLEM: the catalog holds no volume of the series listed by hand"], False
    problems: list[str] = []
    for series, number, book in sorted(held, key=lambda entry: (entry[0], entry[1], entry[2].title)):
        places: Sequence[set[int]] = [volume_numbers(first, last) for _, matters, first, last in book.links if matters]
        if {number} not in places:
            stored = "in no series" if not book.links else "; ".join(map(_shown, book.links))
            problems.append(
                f"PROBLEM: {ascii(book.title)} is volume {number} of {ascii(series)}; the catalog: {stored}"
            )
    names = {series for series, _, _ in held}
    summary = (
        f"Volumes of {len(names)} series listed by hand that the catalog holds: {len(held)}, of which"
        f" {len(held) - len(problems)} are linked at their place in a series that is read in order"
    )
    return [summary, *problems], not problems
