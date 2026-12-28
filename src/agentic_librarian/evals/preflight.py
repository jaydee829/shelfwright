"""A free look at a made-up reader before a paid run (``librarian-eval readers preflight``).

A comparison of two taste tools is only worth paying for when the reader gives the tools
something different to say, and when the picks check of the reader's cases can tell the books
they rated low from the books they liked (GH #258). This module shows both, from the local
eval template:

* what ``get_user_trope_preferences`` (switch off) and ``get_reader_profile`` (switch on)
  return for the reader and for their hold-out variant, and the genres as the profile rates
  them with genre search on (GH #334);
* the genres the Analyst may name with genre search on, and whether the kind the reader's cases
  want (``must_have_genres``) is among them and liked in the profile. Where it is not, the
  Analyst cannot ask for it and a comparison has nothing to show;
* for each picks check the reader's cases make (``must_not_have_genres`` and
  ``must_not_have_tropes``), which of the reader's own books it would fail. A book they rated
  low that the check passes is a bad pick it cannot catch; a book they liked that it fails is
  a good pick it would count against the Librarian. Where the check names a wanted kind, which
  of those books are of it.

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
from agentic_librarian.evals.scorers import fragment_matches, of_wanted_kind
from agentic_librarian.reader_profile import ranking
from agentic_librarian.reader_profile import reads as profile_reads

OLD_TOOL = "get_user_trope_preferences"
NEW_TOOL = "get_reader_profile"
# The same tool as the Analyst holds it with genre search on: its genres are rated.
RATED_TOOL = f"{NEW_TOOL} (genre search on)"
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
    """One distinct set of pick-attribute fragments, and the cases that carry it.

    Attributes:
        case_ids: The cases.
        genres: ``must_not_have_genres``.
        tropes: ``must_not_have_tropes``.
        styles: ``must_not_have_styles``.
        wanted: ``must_have_genres``.
    """

    case_ids: tuple[str, ...]
    genres: tuple[str, ...]
    tropes: tuple[str, ...]
    styles: tuple[str, ...]
    wanted: tuple[str, ...] = ()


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
        reader's cases names a ``must_not_have_*`` or ``must_have_genres`` fragment.
    """
    found: dict[tuple[tuple[str, ...], ...], list[str]] = {}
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
                tuple(picks.must_have_genres),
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


def _wanted_lines(low: list[ShelfBook], liked: list[ShelfBook], other: list[ShelfBook], check: PicksCheck) -> list[str]:
    """How many of the reader's own books are of the check's wanted kind, and which go against their rating."""

    def of_kind(books: list[ShelfBook]) -> list[ShelfBook]:
        return [b for b in books if of_wanted_kind(b.genres, check.wanted, check.genres)]

    lines = [
        f"  Of the wanted kind: {len(of_kind(liked))} of {len(liked)} books liked, {len(of_kind(low))} of"
        f" {len(low)} books rated low, {len(of_kind(other))} of {len(other)} other books"
    ]

    def named(label: str, book: ShelfBook) -> str:
        stored = f"genres {_listed(book.genres)}" if book.genres else "no genre stored"
        return f"    {label}: {ascii(book.title)} ({_rated(book)}): {stored}"

    lines += [named("liked, not of the kind", b) for b in liked if b not in of_kind(liked)]
    lines += [named("rated low, of the kind", b) for b in of_kind(low)]
    return lines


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
    if check.wanted:
        described.append(f"wanted genres {_listed(check.wanted)}")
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
    if check.wanted:
        lines += _wanted_lines(low, liked, other, check)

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


def _profile_problem(tool: str, profile: object) -> str | None:
    """Why a profile tool's result is not a profile with tropes, or None."""
    if isinstance(profile, Failed):
        return f"{tool} raised {profile.error}"
    if not isinstance(profile, dict) or "error" in profile or "basis" not in profile:
        return f"{tool} returned an error result, not a profile"
    return None if profile.get("tropes") else f"{tool} returned no trope"


def _marked(entry: dict[str, Any], text: str) -> str:
    """``text`` when the profile marks the entry as disliked (GH #344), nothing otherwise."""
    return text if entry.get("disliked") else ""


def _rated_genre_lines(profile: dict[str, Any], wanted: Sequence[str]) -> tuple[list[str], list[str]]:
    """The genres of a profile that rates them, as lines, and what is wrong with them."""
    tropes, genres = profile.get("tropes") or [], profile.get("genres") or []

    def counted(number: int, noun: str) -> str:
        return f"{number} {noun}{'' if number == 1 else 's'}"

    lines = [f"  {RATED_TOOL}: {counted(len(tropes), 'trope')}, {counted(len(genres), 'genre')}"]
    if not all({"liked", "rated_low"} <= set(entry) for entry in genres):
        return lines, [f"{RATED_TOOL} did not rate its genres"]
    lines += [
        f"    {n}. {_plain(entry['genre'])} ({entry['books']} books, {entry['liked']} liked,"
        f" {entry['rated_low']} rated low{_marked(entry, ', marked as disliked')})"
        for n, entry in enumerate(genres, start=1)
    ]
    # What the Analyst's instruction tells it to choose from when the request leaves the kind open.
    liked = [entry["genre"] for entry in genres if entry["liked"] > entry["rated_low"]]
    lines.append(f"    Genres liked more often than rated low: {_listed(liked) or 'none'}")
    if wanted and not any(fragment_matches(fragment, liked) for fragment in wanted):
        problem = (
            f"no genre of the wanted kind ({_listed(wanted)}) is liked more often than rated low: the Analyst"
            " cannot take the kind from this profile"
        )
        return lines, [problem]
    return lines, []


def genre_list_lines(names: Sequence[str], wanted: Sequence[str]) -> tuple[list[str], bool]:
    """The genres the Analyst may name with genre search on, as lines to print.

    Args:
        names: The list in the template (``analyst_genres``).
        wanted: The ``must_have_genres`` fragments of the reader's cases.

    Returns:
        The lines, and False when the list is empty (a run would refuse it) or holds no genre of
        the wanted kind. Such a line starts with ``PROBLEM``.
    """
    if not names:
        return ["  PROBLEM: no genre is on enough works for the Analyst's list; a run would be refused"], False
    lines = [f"Genres the Analyst may name ({len(names)}): {_listed(names)}"]
    if not wanted:
        return lines, True
    of_kind = [name for name in names if any(fragment_matches(fragment, [name]) for fragment in wanted)]
    if not of_kind:
        return [*lines, f"  PROBLEM: none of them is of the wanted kind ({_listed(wanted)})"], False
    return [*lines, f"  Of the wanted kind ({_listed(wanted)}): {_listed(of_kind)}"], True


def taste_lines(
    key: str, old: object, profile: object, rated: object, wanted: Sequence[str] = ()
) -> tuple[list[str], bool]:
    """What the Analyst's taste tools returned for one template reader, as lines to print.

    Args:
        key: The template key (a reader's own, or its hold-out variant's).
        old: ``get_user_trope_preferences``'s result, or ``Failed``.
        profile: ``get_reader_profile``'s result, or ``Failed``.
        rated: The same with genre search on (``get_reader_profile_with_genres``), or ``Failed``.
        wanted: The ``must_have_genres`` fragments of the reader's cases.

    Returns:
        The lines, and False when a result is one a comparison could not use: a tool raised,
        a profile is the tool's error result, a tool returned no trope, the genres are not rated,
        or none of the wanted kind is liked. Such a line starts with ``PROBLEM``.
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

    broken = _profile_problem(NEW_TOOL, profile)
    if broken is not None:
        problem(broken)
    if isinstance(profile, dict) and "basis" in profile:
        lines.append(
            f"  {NEW_TOOL} (switch on): basis {profile['basis']}, {profile.get('books_read')} books read,"
            f" {profile.get('books_rated')} rated"
        )
        tropes = profile.get("tropes") or []
        lines.extend(
            f"    {n}. {_plain(entry.get('trope'))} ({entry.get('books')} books, {entry.get('liked')} liked,"
            f" {entry.get('rated_low')} rated low{_marked(entry, ', marked as disliked')})"
            for n, entry in enumerate(tropes, start=1)
        )
        genres = profile.get("genres") or []
        lines.append(
            "    genres: " + (", ".join(f"{_plain(g.get('genre'))} ({g.get('books')})" for g in genres) or "none")
        )
        style = profile.get("style") or {}
        usual = ", ".join(f"{_plain(field)} {_plain(tag)}" for field, tag in (style.get("usual") or {}).items())
        tags = ", ".join(
            _plain(tag.get("tag")) + _marked(tag, " (marked as disliked)") for tag in style.get("tags") or []
        )
        lines.append(
            f"    style: {style.get('books_tagged')} books tagged; usual {usual or 'none'}; tags {tags or 'none'}"
        )

    broken = _profile_problem(RATED_TOOL, rated)
    if broken is not None:
        problem(broken)
    if isinstance(rated, dict) and "basis" in rated:
        genre_lines, wrong = _rated_genre_lines(rated, wanted)
        lines += genre_lines
        for text in wrong:
            problem(text)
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


def analyst_genres(session: Session) -> tuple[str, ...]:
    """The genres the Analyst may name, as this database gives them (``agents/genre_list``)."""
    from agentic_librarian.agents.genre_list import read_genres

    return read_genres(session)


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


def taste_tool_results(url: str, user_id: UUID) -> tuple[object, object, object]:
    """Call the Analyst's taste tools as one reader, on read-only sessions.

    The tools are the app's own functions (``mcp.server``), pointed at ``url`` for the length of
    the call and given the reader through the user context, as a turn gives it. None embeds
    or calls a model.

    Args:
        url: The template's URL.
        user_id: The template reader.

    Returns:
        ``get_user_trope_preferences``'s result, ``get_reader_profile``'s, and the latter's with
        genre search on; ``Failed`` in place of one that raised.
    """
    from agentic_librarian.core.user_context import as_user
    from agentic_librarian.mcp import server

    manager = read_only_manager(url)
    previous = server.db_manager
    server.set_db_manager(manager)
    try:
        with as_user(user_id):
            return (
                _call(server.get_user_trope_preferences),
                _call(server.get_reader_profile),
                _call(server.get_reader_profile_with_genres),
            )
    finally:
        server.set_db_manager(previous)
        manager.engine.dispose()
