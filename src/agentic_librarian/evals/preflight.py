"""A free look at a made-up reader before a paid run (``librarian-eval readers preflight``).

A comparison of two taste tools is only worth paying for when the reader gives the tools
something different to say, and when the picks check of the reader's cases can tell the books
they rated low from the books they liked (GH #258). This module shows both, from the local
eval template:

* what ``get_user_trope_preferences`` (switch off) and ``get_reader_profile`` (switch on)
  return for the reader and for their hold-out variant;
* for each picks check the reader's cases make (``must_not_have_genres`` and
  ``must_not_have_tropes``), which of the reader's own books it would fail. A book they rated
  low that the check passes is a bad pick it cannot catch; a book they liked that it fails is
  a good pick it would count against the Librarian.

It calls no model and embeds nothing. The tools run on sessions the server holds read-only,
and every statement here names its columns, so a template older than the tree's models still
reads. What it cannot do: the template is not migrated to the tree's head as a run database
is, so a tool that needs a newer column can fail here and work in a run.

It prints a reader's trope names, genres and book titles, so it is for made-up readers only;
the command refuses the two real readers.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import Select, create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool

from agentic_librarian.db.models import TROPE_APPROVED, Trope, User, Work
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.evals.cases import Case
from agentic_librarian.evals.constants import READ_ONLY_SESSION
from agentic_librarian.evals.personas import template_email
from agentic_librarian.evals.scorers import fragment_matches
from agentic_librarian.reader_profile import ranking
from agentic_librarian.reader_profile import reads as profile_reads

OLD_TOOL = "get_user_trope_preferences"
NEW_TOOL = "get_reader_profile"
# How many of the low-rated books' trope names are listed, to correct the fragments from.
TROPE_CENSUS = 40


@dataclass(frozen=True)
class ShelfBook:
    """One book of a reader's history, with what the picks check reads of a pick."""

    title: str
    rating: int | None
    genres: tuple[str, ...]
    tropes: tuple[str, ...]


@dataclass(frozen=True)
class PicksCheck:
    """One distinct set of ``must_not_have_*`` fragments, and the cases that carry it."""

    case_ids: tuple[str, ...]
    genres: tuple[str, ...]
    tropes: tuple[str, ...]
    styles: tuple[str, ...]


@dataclass(frozen=True)
class Failed:
    """A tool that raised: the exception's class only, since a message can quote a statement."""

    error: str


def _plain(text: object) -> str:
    """Text any terminal can print: characters outside ASCII are written as escapes."""
    return str(text).encode("ascii", "backslashreplace").decode("ascii")


def _listed(values: Iterable[object]) -> str:
    return ", ".join(_plain(value) for value in values)


# --- the reader's cases ------------------------------------------------------------------------


def picks_checks(cases: Iterable[Case], reader: str) -> list[PicksCheck]:
    """The distinct pick-attribute checks the reader's cases make, each with its case ids.

    Args:
        cases: The loaded cases.
        reader: The reader's key.

    Returns:
        One entry per distinct set of fragments, in the order first met; empty when none of the
        reader's cases names a ``must_not_have_*`` fragment.
    """
    found: dict[tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]], list[str]] = {}
    for case in sorted(cases, key=lambda c: c.id):
        if case.reader != reader:
            continue
        for step in case.steps:
            picks = step.expect.picks if step.expect is not None else None
            if picks is None:
                continue
            key = (
                tuple(picks.must_not_have_genres),
                tuple(picks.must_not_have_tropes),
                tuple(picks.must_not_have_styles),
            )
            if any(key) and case.id not in found.setdefault(key, []):
                found[key].append(case.id)
    return [PicksCheck(tuple(ids), *key) for key, ids in found.items()]


# --- which books a check would fail ------------------------------------------------------------


def tripped_by(book: ShelfBook, check: PicksCheck) -> list[str]:
    """The stored genres and tropes of a book that the check's fragments match.

    The same matching as ``scorers.constraints_in_picks`` (``fragment_matches``). Style
    fragments are not looked at: a shelf is read without style tags.

    Returns:
        ``genre 'Name'`` and ``trope 'Name'`` entries; empty when the check would pass the book
        (or could not check it, for a book with nothing stored).
    """
    hits = [f"genre {ascii(g)}" for g in book.genres if any(fragment_matches(f, [g]) for f in check.genres)]
    hits += [f"trope {ascii(t)}" for t in book.tropes if any(fragment_matches(f, [t]) for f in check.tropes)]
    return hits


def _rated(book: ShelfBook) -> str:
    return "unrated" if book.rating is None else f"rated {book.rating}"


def _stored(book: ShelfBook) -> str:
    genres = f"genres {_listed(book.genres)}" if book.genres else "no genre stored"
    tropes = f"tropes {_listed(book.tropes)}" if book.tropes else "no approved trope"
    return f"{genres}; {tropes}"


def shelf_lines(
    books: Sequence[ShelfBook], *, level: float, check: PicksCheck, approved_tropes: Iterable[str]
) -> list[str]:
    """How one picks check sorts a reader's own books, as lines to print.

    Books are grouped as the reader profile groups them against the reader's baseline
    (``ranking.is_rated_low`` and ``ranking.is_liked``). In each group the books the check
    would fail and pass are counted, and the ones that go against their rating are listed with
    what is stored for them: a low-rated book the check passes, a liked book it fails. The
    other books are all listed, since their rating says nothing about which way they should go.

    Args:
        books: The reader's books.
        level: The reader's baseline (``ranking.baseline``).
        check: The check.
        approved_tropes: Every approved trope name in the database, to find trope fragments
            that can never match.

    Returns:
        The lines.
    """
    described = [f"genres {_listed(check.genres)}"] if check.genres else []
    if check.tropes:
        described.append(f"tropes {_listed(check.tropes)}")
    lines = [f"Picks check of {', '.join(check.case_ids)} ({'; '.join(described) or 'no genre or trope fragment'}):"]
    if check.styles:
        lines.append(f"  Its style fragments ({_listed(check.styles)}) are not looked at here.")

    low = [b for b in books if ranking.is_rated_low(b.rating, level)]
    liked = [b for b in books if ranking.is_liked(b.rating, level)]
    other = [b for b in books if b not in low and b not in liked]

    def group(heading: str, members: list[ShelfBook], show: str) -> None:
        fails = [b for b in members if tripped_by(b, check)]
        passes = [b for b in members if not tripped_by(b, check)]
        lines.append(f"  {heading}: {len(fails)} would fail the check, {len(passes)} would pass it")
        if show in ("passes", "all"):
            lines.extend(f"    passes: {ascii(b.title)} ({_rated(b)}): {_stored(b)}" for b in passes)
        if show in ("fails", "all"):
            lines.extend(f"    fails: {ascii(b.title)} ({_rated(b)}): {', '.join(tripped_by(b, check))}" for b in fails)

    group(f"Books rated low ({len(low)})", low, "passes")
    group(f"Books liked ({len(liked)})", liked, "fails")
    group(f"Other books ({len(other)}), unrated or rated in between", other, "all")

    if check.tropes:
        names = list(approved_tropes)
        unmatched = [f for f in check.tropes if not any(fragment_matches(f, [name]) for name in names)]
        lines.append(
            f"  Trope fragments that match no approved trope name in this template: {_listed(unmatched)}"
            if unmatched
            else "  Every trope fragment matches an approved trope name in this template."
        )
    census = Counter(trope for book in low for trope in book.tropes)
    if census:
        ranked = sorted(census.items(), key=lambda item: (-item[1], item[0]))[:TROPE_CENSUS]
        lines.append(
            "  Tropes on the books rated low, most common first: "
            + ", ".join(f"{_plain(name)} ({count})" for name, count in ranked)
        )
    return lines


# --- what the two taste tools returned ---------------------------------------------------------


def taste_lines(key: str, old: object, profile: object) -> tuple[list[str], bool]:
    """What the two taste tools returned for one template reader, as lines to print.

    Args:
        key: The template key (a reader's own, or its hold-out variant's).
        old: ``get_user_trope_preferences``'s result, or ``Failed``.
        profile: ``get_reader_profile``'s result, or ``Failed``.

    Returns:
        The lines, and False when a result is one a comparison could not use: a tool raised,
        the profile is the tool's error result, or a tool returned no trope. Such a line starts
        with ``PROBLEM``.
    """
    lines = [f"{key}:"]
    ok = True

    def problem(text: str) -> None:
        nonlocal ok
        ok = False
        lines.append(f"  PROBLEM: {text}")

    if isinstance(old, Failed):
        problem(f"{OLD_TOOL} raised {old.error}")
    elif not isinstance(old, list) or not old:
        problem(f"{OLD_TOOL} returned no trope")
    else:
        lines.append(
            f"  {OLD_TOOL} (switch off): " + "; ".join(f"{n}. {_plain(name)}" for n, name in enumerate(old, start=1))
        )

    if isinstance(profile, Failed):
        problem(f"{NEW_TOOL} raised {profile.error}")
    elif not isinstance(profile, dict) or "error" in profile or "basis" not in profile:
        problem(f"{NEW_TOOL} returned an error result, not a profile")
    else:
        lines.append(
            f"  {NEW_TOOL} (switch on): basis {profile['basis']}, {profile.get('books_read')} books read,"
            f" {profile.get('books_rated')} rated"
        )
        tropes = profile.get("tropes") or []
        if not tropes:
            problem(f"{NEW_TOOL} returned no trope")
        lines.extend(
            f"    {n}. {_plain(entry.get('trope'))} ({entry.get('books')} books, {entry.get('liked')} liked,"
            f" {entry.get('rated_low')} rated low)"
            for n, entry in enumerate(tropes, start=1)
        )
        genres = profile.get("genres") or []
        lines.append(
            "    genres: " + (", ".join(f"{_plain(g.get('genre'))} ({g.get('books')})" for g in genres) or "none")
        )
        style = profile.get("style") or {}
        usual = ", ".join(f"{_plain(field)} {_plain(tag)}" for field, tag in (style.get("usual") or {}).items())
        tags = ", ".join(_plain(tag.get("tag")) for tag in style.get("tags") or [])
        lines.append(
            f"    style: {style.get('books_tagged')} books tagged; usual {usual or 'none'}; tags {tags or 'none'}"
        )
    return lines, ok


# --- the database ------------------------------------------------------------------------------


def template_users_select(emails: Sequence[str]) -> Select:
    """(email, user id) of the given template users."""
    return select(User.email, User.id).where(User.email.in_(list(emails)))


def titles_select(work_ids: Sequence[UUID]) -> Select:
    """(work id, title) of the given works."""
    return select(Work.id, Work.title).where(Work.id.in_(list(work_ids)))


def approved_trope_names_select() -> Select:
    """The name of every approved trope."""
    return select(Trope.name).where(Trope.status == TROPE_APPROVED).order_by(Trope.name)


def template_user_ids(session: Session, keys: Sequence[str]) -> dict[str, UUID]:
    """The template user id of each template key that has one."""
    emails = {template_email(key): key for key in keys}
    return {emails[email]: user_id for email, user_id in session.execute(template_users_select(list(emails)))}


def approved_trope_names(session: Session) -> list[str]:
    """Every approved trope name in the database."""
    return list(session.execute(approved_trope_names_select()).scalars())


def read_shelf(session: Session, user_id: UUID) -> tuple[list[ShelfBook], float]:
    """A reader's books as the picks check would see them, and the reader's baseline.

    One entry per book, rated as the reader profile rates it (``ranking.collapse_reads``: its
    latest rated read). Genres are the work's; tropes are its approved tropes
    (``records.approved_tropes``, the query a pick's tropes come from).

    Args:
        session: An open session on the template.
        user_id: The template reader.

    Returns:
        The books, most recently finished first, and ``ranking.baseline`` over them.
    """
    from agentic_librarian.evals.records import approved_tropes

    reads = [tuple(row) for row in session.execute(profile_reads.history_select(user_id))]
    books = ranking.collapse_reads(reads)
    if not books:
        return [], ranking.baseline(books)
    genres = dict(session.execute(profile_reads.genres_select(user_id)).all())
    titles = dict(session.execute(titles_select(list(books))).all())
    tropes = approved_tropes(session, books)
    ordered = sorted(books.items(), key=lambda item: (-item[1].finished.toordinal(), str(item[0])))
    shelf = [
        ShelfBook(
            title=titles.get(work_id, str(work_id)),
            rating=book.rating,
            genres=tuple(genres.get(work_id) or ()),
            tropes=tuple(tropes.get(work_id, ())),
        )
        for work_id, book in ordered
    ]
    return shelf, ranking.baseline(books)


class _ReadOnlyManager(DatabaseManager):
    """The app's DatabaseManager on one URL, every session read-only at the server."""

    def _initialize(self) -> None:
        if self._engine is not None:
            return
        self._engine = create_engine(
            self._db_url, hide_parameters=True, poolclass=NullPool, connect_args={"options": READ_ONLY_SESSION}
        )
        self._SessionFactory = sessionmaker(bind=self._engine)


def read_only_manager(url: str) -> DatabaseManager:
    """A manager whose sessions cannot write, for running the app's read tools on a template."""
    return _ReadOnlyManager(url)


def _call(tool: Any) -> object:
    try:
        return tool()
    except Exception as error:  # noqa: BLE001 - shown as a PROBLEM line; the message may quote a statement
        return Failed(type(error).__name__)


def taste_tool_results(url: str, user_id: UUID) -> tuple[object, object]:
    """Call the Analyst's two taste tools as one reader, on read-only sessions.

    The tools are the app's own functions (``mcp.server``), pointed at ``url`` for the length of
    the call and given the reader through the user context, as a turn gives it. Neither embeds
    nor calls a model.

    Args:
        url: The template's URL.
        user_id: The template reader.

    Returns:
        ``get_user_trope_preferences``'s result and ``get_reader_profile``'s result; ``Failed``
        in place of one that raised.
    """
    from agentic_librarian.core.user_context import as_user
    from agentic_librarian.mcp import server

    manager = read_only_manager(url)
    previous = server.db_manager
    server.set_db_manager(manager)
    try:
        with as_user(user_id):
            return _call(server.get_user_trope_preferences), _call(server.get_reader_profile)
    finally:
        server.set_db_manager(previous)
        manager.engine.dispose()
