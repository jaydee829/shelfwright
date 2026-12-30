"""Which books the Librarian is given, in what order, and in what words (GH #347, ADR-124). Pure.

**The order.** The best book of each idea in turn, then the second best of each, so that three safe books cannot
crowd out a stretch. The first idea that lies close comes first and the stretch second, so that a reader who wants
two books gets one of each. **Within an idea** (`_in_order`, the one place that says so): for a close idea our best
good match leads and what the web named comes second; for the stretch the web's leads and our best comes second. A
stretch is where a book the reader would never have met counts most; and a close idea begins with a book whose tags
were held against the request, which nobody has done for the web's.

**The find that is kept for an idea is always in the answer**, however many books of ours there are: the reserve
grows for it (`shown`). It was paid for, and the Librarian cannot weigh what it never hears of. **A second find**, which
only an idea that the catalog does not meet keeps (GH #414), is that idea's second book: it comes in the round of second
books, behind every idea's best, so it fills the asked count only where another idea found nothing, and else stands in
the reserve.

**A re-read** is at most one in the whole answer, stands for an idea that lies close, and comes after every idea has
had the chance of a new book: so never in the place of the stretch. When the reader asked for re-reads they come
first and are not limited.

**With the Critic as a step** (`ideas/critic.py`) it ranks the books of each idea, those of ours and the web's alike, and
the spread stays as it is (`spread`). Each book then has the Critic's sentence, or the mark that nobody has checked it.

**The answer** is what the model reads, so it is short: empty entries are left out, and long texts are cut. What the
reader asked for and refuses is in it word for word, with how much of it our tags could say.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from agentic_librarian.chat.thread_note import clean_field
from agentic_librarian.ideas.answer import Idea
from agentic_librarian.ideas.finds import Dropped, Kept
from agentic_librarian.ideas.phrases import ToCheck
from agentic_librarian.ideas.scouts import Find, ScoutBook, told_from
from agentic_librarian.ideas.search import FoundBook, IdeaResult
from agentic_librarian.ideas.turn_state import Given

# Beside the books that were asked for, for one that cannot be presented or has what the reader refuses.
IN_RESERVE = 3

_MAX_DESCRIPTION_CHARS = 350
_MAX_PAGES_CHARS = 400
_MAX_MESSAGE_CHARS = 1000
_MAX_GENRES = 5

_WHY_LEFT_OUT: Mapping[Dropped, str] = {
    "held_back": "on their To Read list, marked Not for me, or offered lately",
    "already_read": "read already",
    "to_avoid": "has something they want to avoid",
    "not_as_asked": "is not what they asked for",
    "not_new": "is not a new book",
    "another_kind": "is another kind of book",
    "later_volume": "is a later volume than their next",
    "not_found": "was named by the web, and no such book was found",
    "no_room": "is new to us, and three new books at a time is the most",
    "given_before": "was given to you by the search before this one",
}


# --- which books, in what order -------------------------------------------------------------------------------------


@dataclass(frozen=True)
class ForIdea:
    """What the catalog and the web hold for one idea.

    Attributes:
        number: The idea's number in the answer, from 1.
        idea: The idea.
        catalog: What the catalog holds; None when it could not be searched.
        web: The web's find that may be offered; None when there is none.
        more_web: Its finds after that one, in the web's order (`finds.MOST_KEPT_WITHOUT_CATALOG`); empty without
            ``web``.
    """

    number: int
    idea: Idea
    catalog: IdeaResult | None = None
    web: Kept | None = None
    more_web: tuple[Kept, ...] = ()


@dataclass(frozen=True)
class Pick:
    """A book to hand over.

    Attributes:
        book: The book.
        idea: The number of the idea it was found for; None when there were no ideas.
        find: What the web, or a book source, said of it; None when only the catalog has it.
        in_catalog_search: Whether the catalog's own search found it.
        new: Whether it came into the catalog in this turn.
        why_it_suits: The Critic's sentence for the reader; empty without a Critic, or when it gave none.
        unchecked: Whether a Critic should have judged it and did not.
    """

    book: FoundBook
    idea: int | None = None
    find: Find | None = field(default=None, repr=False)
    in_catalog_search: bool = True
    new: bool = False
    why_it_suits: str = field(default="", repr=False)
    unchecked: bool = False

    @property
    def given(self) -> Given:
        """The book as the turn remembers it."""
        return Given(self.book.work_id, self.book.title, self.book.authors)


def choose(ideas: Sequence[ForIdea], *, rereads: bool, given: Sequence[Given]) -> Iterator[Pick]:
    """The books to offer, in order, each once.

    Args:
        ideas: What was found for each idea.
        rereads: Whether the reader asked for books they have read.
        given: The books the Librarian has been given before in this turn.
    """
    finds = [
        Pick(kept.book, one.number, kept.find, in_catalog_search=False, new=kept.new)
        for one in ideas
        for kept in ((one.web, *one.more_web) if one.web else ())
    ]
    new = {one.number: _in_order(one, finds) for one in ideas}
    again = {one.number: _re_reads(one) for one in ideas}
    return spread(ideas, new, again, rereads=rereads, given=given)


def spread(
    ideas: Sequence[ForIdea],
    new: Mapping[int | None, Sequence[Pick]],
    again: Mapping[int | None, Sequence[Pick]],
    *,
    rereads: bool,
    given: Sequence[Given],
) -> Iterator[Pick]:
    """The best book of each idea in turn, then the second of each, and at most one book to read again.

    Args:
        ideas: The ideas. None at all: the books of a plain search, under the number None.
        new: For each idea its new books, best first.
        again: For each idea the books to read again, best first.
        rereads: Whether the reader asked for those: they then come first and are not limited.
        given: The books the Librarian has been given before in this turn.
    """
    taken = list(given)

    def first_left(picks: Iterable[Pick]) -> Pick | None:
        for pick in picks:
            if not any(pick.given.same_as(other) for other in taken):
                taken.append(pick.given)
                return pick
        return None

    stretches = {one.number for one in ideas if one.idea.reach == "stretch"}
    in_turn = _close_then_stretch(ideas) or [None]
    if rereads:
        new = {number: [*again[number], *books] for number, books in new.items()}
    without: list[int | None] = []
    for number in in_turn:
        pick = first_left(new[number])
        if pick is None:
            without.append(number)
        else:
            yield pick

    close = [number for number in [*without, *in_turn] if number not in stretches]
    re_read = None if rereads else first_left(pick for number in close for pick in again[number])
    stands_for_an_idea = re_read is not None and re_read.idea in without
    if re_read is not None and stands_for_an_idea:
        yield re_read
    more = True
    while more:
        found = [pick for number in in_turn if (pick := first_left(new[number])) is not None]
        yield from found
        more = bool(found)
    if re_read is not None and not stands_for_an_idea:
        yield re_read


def _close_then_stretch(ideas: Sequence[ForIdea]) -> list[int | None]:
    close = [one.number for one in ideas if one.idea.reach == "close"]
    stretch = [one.number for one in ideas if one.idea.reach == "stretch"]
    return [*close[:1], *stretch, *close[1:]]


def _in_order(one: ForIdea, finds: Sequence[Pick]) -> list[Pick]:
    """The new books for one idea, in code's order. The owner's decision of 2026-12-28 (PR #364): it holds where no
    Critic ranks them (`ideas/critic.py`). It stands here alone.

    A book of ours that the web named as well, for this idea or another (``finds``), has what its pages say. The idea's
    finds after its first come behind all of its other books.
    """
    ours = []
    for book in one.catalog.good if one.catalog else ():
        pick = Pick(book, one.number)
        ours.append(replace(pick, find=next((webs.find for webs in finds if webs.given.same_as(pick.given)), None)))
    mine = [find for find in finds if find.idea == one.number]
    if not mine:
        return ours
    webs, *more = mine
    webs = next((pick for pick in ours if pick.given.same_as(webs.given)), webs)
    rest = [pick for pick in ours if pick is not webs]
    # What both found stands where the better of the two would.
    leads = one.idea.reach == "stretch" or webs in ours[:1]
    ordered = [webs, *rest] if leads else [*rest[:1], webs, *rest[1:]]
    return [*ordered, *(pick for pick in more if not any(pick.given.same_as(other.given) for other in ordered))]


def shown(picks: Iterable[Pick], count: int) -> tuple[list[Pick], list[Pick]]:
    """The books to present and those in reserve.

    Args:
        picks: All that may be offered, in order (`choose`).
        count: How many the reader wants.

    Returns:
        The first ``count``; then `IN_RESERVE` more, and every later one that the web named.
    """
    picks = list(picks)
    enough = count + IN_RESERVE
    return picks[:count], [*picks[count:enough], *(pick for pick in picks[enough:] if pick.find is not None)]


def found_something(one: ForIdea) -> bool:
    """Whether there is a new book for an idea, given already or not."""
    return one.web is not None or bool(one.catalog and one.catalog.good)


def _re_reads(one: ForIdea) -> list[Pick]:
    return [Pick(book, one.number) for book in (one.catalog.re_reads if one.catalog else ())]


# --- in what words ----------------------------------------------------------------------------------------------------


def answer(
    *,
    books: Sequence[Pick],
    reserve: Sequence[Pick],
    ideas: Sequence[ForIdea],
    asked_for: Sequence[ToCheck],
    to_avoid: Sequence[ToCheck],
    message: str,
    left_out: Mapping[Dropped, int],
    missing: Sequence[str],
    unsettled: Sequence[str] = (),
    critic_left_out: Mapping[str, int] | None = None,
) -> dict[str, Any]:
    """What the Librarian is told.

    Args:
        books: The books to present, in order.
        reserve: The next ones.
        ideas: What was found for each idea.
        asked_for: What the reader asked for, in the Analyst's words.
        to_avoid: What they refuse, in the Analyst's words and in those the Librarian passed on.
        message: The reader's own message.
        left_out: How many books were left out, by reason.
        missing: What did not work this time, in sentences.
        unsettled: What stands both among the wishes and among the refusals, and what was done about it.
        critic_left_out: How many the Critic left out, by its reason in words. None: there is no Critic in this
            search, and the answer says who has not checked the web's books.
    """
    all_told = [*books, *reserve]
    used = {pick.idea for pick in all_told}
    # An idea whose books were given for another one, or earlier in the turn, did find something.
    empty = [one for one in ideas if one.number not in used and not found_something(one)]
    said = clean_field(message, _MAX_MESSAGE_CHARS + 1)
    told = {
        "books": [_told(pick) for pick in books],
        "in_reserve": [_told(pick) for pick in reserve],
        "ideas": [_idea(one) for one in ideas],
        "nothing_found": [_nothing_found(one, mark=critic_left_out is not None) for one in empty],
        "the_reader_wrote": said if len(said) <= _MAX_MESSAGE_CHARS else f"{said[:_MAX_MESSAGE_CHARS]} (cut short)",
        "asked_for": [_entry(entry) for entry in asked_for],
        "to_avoid": [_entry(entry) for entry in to_avoid],
        "unsettled": list(unsettled),
        "not_checked": _not_checked(all_told) if critic_left_out is None else "",
        "left_out": {_WHY_LEFT_OUT[why]: number for why, number in left_out.items() if why in _WHY_LEFT_OUT}
        | dict(critic_left_out or {}),
        "missing": list(missing),
    }
    # The two lists are always there: an empty one says that nothing was asked for, or refused.
    return {key: value for key, value in told.items() if value or key in ("books", "asked_for", "to_avoid")}


def _told(pick: Pick) -> dict[str, Any]:
    book = pick.book
    sources = [*(["our catalog"] if pick.in_catalog_search else []), *(told_from(pick.find) if pick.find else [])]
    entry = {
        "work_id": str(book.work_id),
        "title": book.title,
        "authors": list(book.authors),
        "year": book.year,
        "idea": pick.idea,
        "why_it_suits": pick.why_it_suits,
        "unchecked": pick.unchecked or None,
        "from": " and ".join(sources),
        "genres": list(book.genres[:_MAX_GENRES]),
        "description": _cut(book.description, _MAX_DESCRIPTION_CHARS),
        "pages_say": _cut(clean_field(pick.find.pages_say, _MAX_PAGES_CHARS + 1), _MAX_PAGES_CHARS)
        if pick.find
        else "",
        "tropes": list(book.tropes),
        "shares_with_idea": list(book.shares),
        "not_known_to_be": list(book.not_known),
        "series": _series(book),
        "re_read": _read_before(book),
        "analysis": "" if book.tropes else "new to us, analysis still running" if pick.new else "none yet",
    }
    return {key: value for key, value in entry.items() if value not in ("", None, [])}


def _not_checked(picks: Sequence[Pick]) -> str:
    """What the Librarian must read for itself when no Critic has checked the books found outside the catalog."""
    outside = [pick for pick in picks if pick.find and not pick.in_catalog_search]
    if not outside:
        return ""
    if any(isinstance(pick.find, ScoutBook) for pick in outside):
        return (
            "Nobody has checked the books found outside our catalog against asked_for or to_avoid, beyond the genres"
            " shown: read what is said of them."
        )
    return (
        "Nobody has checked the books from the web against asked_for or to_avoid, beyond the genres shown: read what"
        " their pages say."
    )


def _idea(one: ForIdea) -> dict[str, Any]:
    idea = one.idea
    return {
        "idea": one.number,
        "reach": idea.reach,
        "kind": clean_field(idea.kind),
        "what": clean_field(idea.book_like, 300),
        "why": clean_field(idea.why, 300),
    }


def _nothing_found(one: ForIdea, *, mark: bool) -> dict[str, Any]:
    # The Critic is not asked about the nearest: they are no matches. So where it checks the others, they say so.
    nearest = [
        {
            "work_id": str(book.work_id),
            "title": book.title,
            "authors": list(book.authors),
            "shares_with_idea": list(book.shares),
            "not_known_to_be": list(book.not_known),
            "stands_in_for": book.stands_in_for or "",
            "unchecked": mark,
        }
        for book in (one.catalog.nearest if one.catalog else ())
    ]
    return {"idea": one.number, "nearest": [{key: value for key, value in near.items() if value} for near in nearest]}


def _entry(entry: ToCheck) -> dict[str, str]:
    # `refused` is not told: it stands on "nothing but romance" as well, which asks for romance.
    return {"words": clean_field(entry.said, 200), "our_tags_can_tell": entry.names_say}


def _series(book: FoundBook) -> str:
    place = book.place
    if place is None or place.position is None:
        return f"part of '{clean_field(place.series)}'" if place else ""
    at = f"{place.position.normalize():f}"
    end = "" if place.position_end is None else f" to {place.position_end.normalize():f}"
    first = place.is_next and not place.highest_read
    theirs = ", where to begin" if first else ", the reader's next volume" if place.is_next else ""
    return f"volume {at}{end} of '{clean_field(place.series)}'{theirs}"


def _read_before(book: FoundBook) -> str:
    if not book.re_read:
        return ""
    rated = f", rated {book.rating} of 5" if book.rating is not None else ""
    return f"last read {book.last_read:%Y}{rated}" if book.last_read else "read before"


def _cut(text: str, limit: int) -> str:
    line = " ".join(text.split())
    return line if len(line) <= limit else f"{line[:limit].rstrip()} (cut short)"


def totals(ideas: Iterable[ForIdea], dropped: Iterable[Mapping[Dropped, int]]) -> Counter[Dropped]:
    """How many books were left out by reason, of the catalog's matches and of the web's finds. A match for two ideas
    counts for each."""
    counted: Counter[Dropped] = Counter()
    for one in ideas:
        counted.update(one.catalog.left_out if one.catalog else {})
    for finds in dropped:
        counted.update(finds)
    return counted
