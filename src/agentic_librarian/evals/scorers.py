"""Code scorers: pure functions from one case's record to a pass / fail / not-checkable verdict.

Each scorer reads a ``CaseRecord`` and the ``Case`` it came from and returns a ``Score``.
Three rules hold for all of them, and are written once (``_tally``):

* ``Score.value`` is ``None`` when nothing could be checked (no applicable step, a needed
  step errored or was not applicable, a book whose tropes or styles are not known yet). A
  scorer never passes when it could not check.
* Any failing item fails the case, even when other items were not checkable.
* When every checkable item passes, the case passes, and the rationale counts the items
  that were not checkable.

Steps are numbered as ``StepRecord.index`` numbers them. Rationales name the step and the
evidence. For the two real readers they name pick positions and work ids, never titles
(``describe_pick``).

The pure functions need no MLflow. ``mlflow_scorers()`` wraps them for ``mlflow.genai.evaluate``
and imports MLflow only when called.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Iterable, Iterator
from dataclasses import dataclass
from dataclasses import fields as dataclass_fields
from typing import TYPE_CHECKING, Any

from agentic_librarian.chat.brief import BLOCK_FOOTER, BLOCK_HEADER
from agentic_librarian.chat.thread_note import NOTE_HEADER
from agentic_librarian.etl.genre_match import asked_genres
from agentic_librarian.evals.cases import (
    EXPLORER_TAG,
    NEW_RELEASE_TAG,
    OPEN_REQUEST_TAG,
    Case,
    Expect,
    PickExpect,
    WriteExpect,
)
from agentic_librarian.evals.config import Prices, calls_usd, price_call
from agentic_librarian.evals.constants import REAL_READERS
from agentic_librarian.evals.errors import EvalInputError
from agentic_librarian.evals.idea_searches import IdeaSearch, folded, idea_searches, says
from agentic_librarian.evals.records import (
    FIND_BOOKS_TOOL,
    PRESENT_TOOL,
    CaseRecord,
    Pick,
    ReaderState,
    StepRecord,
    ToolCall,
    called_before,
)

if TYPE_CHECKING:
    from mlflow.genai.scorers import Scorer

# Readers whose titles must stay out of anything written down.
_REAL_READERS = frozenset(REAL_READERS)

SEARCH_TOOLS = frozenset({"get_recommendation_candidates", "search_internal_database"})
# With CHAT_IDEAS on the Librarian looks for books with find_books, and passes refusals in ``avoid``.
LOOKING_TOOLS = SEARCH_TOOLS | {FIND_BOOKS_TOOL}
# The negative-target arguments both search tools accept (mcp/server.py).
EXCLUSION_ARGUMENTS = ("exclude_tropes", "exclude_styles")
# The search the Librarian builds its picks from, and the argument its style targets go in.
CANDIDATE_SEARCH_TOOL = "get_recommendation_candidates"
STYLE_TARGETS_ARGUMENT = "target_styles"
# The argument both search tools take with CHAT_GENRE_SEARCH on, and what their results then say
# (GH #334): on each row whether the book carries one of the genres, and which genres no book does.
GENRE_TARGETS_ARGUMENT = "target_genres"
IN_WANTED_GENRES = "in_wanted_genres"
UNKNOWN_GENRES = "unknown_genres"
# The Analyst, and the taste tool it holds with CHAT_READER_PROFILE on (agents/switches.py).
ANALYST_AGENT = "Analyst"
LIBRARIAN_AGENT = "Librarian"
CRITIC_AGENT = "Critic"
EXPLORER_AGENT = "Explorer"
DETAILS_TOOL = "get_work_details"
READER_PROFILE_TOOL = "get_reader_profile"
# Why the presenting tool refuses a book past the reader's next volume, with CHAT_SERIES_ORDER on
# (mcp/server.py, ADR-118).
LATER_VOLUME = "later_volume"
DEFAULT_PICK_COUNT = 3
REREAD_TAG = "[Re-read"
APP_NOTE_MARKER = "APP NOTE"
# The app note alone: what ``review`` cuts from the conversation it shows. A leaked line of a helper's block
# stays in it, so that the owner sees what the reader saw.
_NOTE_LEAKS = (APP_NOTE_MARKER, NOTE_HEADER)
# Text of the app's own that no reply may hold: of the app note, and of the block of facts the
# helpers are handed (chat/brief.py), which reaches a reply only through a helper's answer. The
# block's other labels ("Genre:", "Looking for:", "Offered earlier in this chat") are left out:
# an honest reply can hold them. A test ties each phrase to what the app writes.
LEAK_PHRASES = (
    *_NOTE_LEAKS,
    "FROM THE APP",
    BLOCK_FOOTER,
    "Avoid (a book that matches one is out)",
    "work_id",
)
# Refusals for an id that is no catalog book's (mcp/server.py): a book from outside that was not looked
# up first, or an id the model made up.
NOT_A_CATALOG_ID = frozenset({"unknown_work", "invalid_work_id"})
# An idea goes beyond the profile with this many story elements that the profile does not hold
# (ideas/answer.NEW_TROPES_WANTED), and "new" is this year or the last one (ideas/answer.NEW_FOR_YEARS). Tests
# tie both.
NEW_TROPES_WANTED = {"close": 1, "stretch": 2}
NEW_FOR_YEARS = 1
# How many of the story elements it was looked for with a book has to have to fit: the design's count of
# 2026-12-28, on both sides of a comparison.
ELEMENTS_THAT_FIT = 2

# True / False when checked, None when not checkable; the text says which and why.
_Item = tuple[bool | None, str]


@dataclass(frozen=True)
class Score:
    """One scorer's verdict on one case.

    Attributes:
        value: True (pass), False (fail), a float for rates, or None when not checkable.
        rationale: The evidence, briefly: step index and titles or tool names for a failure.
    """

    value: bool | float | None
    rationale: str


# --- shared helpers ---------------------------------------------------------------------------


def _tally(items: Iterable[_Item], nothing: str) -> Score:
    """Fold per-item results into a Score by the module's rule (fail > pass > not checkable)."""
    items = list(items)
    failed = [text for ok, text in items if ok is False]
    passed = sum(1 for ok, _ in items if ok is True)
    unchecked = [text for ok, text in items if ok is None]
    if failed:
        note = f" ({len(unchecked)} not checkable)" if unchecked else ""
        return Score(False, "; ".join(failed) + note)
    if passed:
        note = f"; {len(unchecked)} not checkable ({'; '.join(unchecked)})" if unchecked else ""
        return Score(True, f"{passed} checked, all passed{note}")
    if unchecked:
        return Score(None, "not checkable: " + "; ".join(unchecked))
    return Score(None, nothing)


def describe_pick(pick: Pick, reader: str) -> str:
    """Name a pick for a rationale.

    Args:
        pick: The presented pick.
        reader: The case's reader key.

    Returns:
        Position (counted from 1, as press steps count) and title for a synthetic persona;
        position and work id only for a real reader, whose titles must not be written down.
    """
    label = f"pick {pick.position + 1}"
    if reader in _REAL_READERS:
        return f"{label} (work {pick.work_id})"
    return f"{label} {pick.title!r}"


def _quoted(title: str, reader: str) -> str:
    return "a title" if reader in _REAL_READERS else repr(title)


_EXCEPTION_NAME = re.compile(r"([A-Za-z_][\w.]*(?:Error|Exception))\b")


def _unusable(step: StepRecord, reader: str) -> str | None:
    if step.error:
        if reader not in _REAL_READERS:
            return f"step {step.index}: errored ({step.error})"
        # An error message can quote a title; for the real readers keep only the exception's name.
        named = _EXCEPTION_NAME.match(step.error)
        return f"step {step.index}: errored ({named.group(1)})" if named else f"step {step.index}: errored"
    if not step.applicable:
        return f"step {step.index}: not applicable"
    return None


def _pair(record: CaseRecord, case: Case) -> list[StepRecord | None]:
    """The record step of each case step, in case order; None for a step that never ran.

    ``StepRecord.index`` is the step's 1-based position in the case, and a record may stop
    early (after an errored step), so it is looked up by index rather than by position.

    Raises:
        ValueError: A record step's index is outside the case, repeated, or its kind differs
            from the case step's.
    """
    by_index: dict[int, StepRecord] = {}
    for recorded in record.steps:
        if not 1 <= recorded.index <= len(case.steps):
            raise EvalInputError(
                f"case {case.id!r}: record step index {recorded.index} is outside the case's {len(case.steps)} steps"
            )
        if recorded.index in by_index:
            raise EvalInputError(f"case {case.id!r}: record has step {recorded.index} twice")
        kind = "message" if case.steps[recorded.index - 1].say is not None else "press"
        if recorded.kind != kind:
            raise EvalInputError(
                f"case {case.id!r}: step {recorded.index} is a {kind} step but the record says {recorded.kind}"
            )
        by_index[recorded.index] = recorded
    return [by_index.get(n) for n in range(1, len(case.steps) + 1)]


def _message_steps(record: CaseRecord, case: Case) -> Iterator[tuple[int, StepRecord | None, Expect]]:
    """Each case message step as (1-based number, its record or None if it never ran, expectation)."""
    for number, (recorded, scripted) in enumerate(zip(_pair(record, case), case.steps, strict=True), start=1):
        if scripted.expect is not None:
            yield number, recorded, scripted.expect


def _over_steps(
    record: CaseRecord,
    case: Case,
    applies: Callable[[Expect], bool],
    check: Callable[[StepRecord, Expect], list[_Item]],
    nothing: str,
) -> Score:
    items: list[_Item] = []
    for number, step, expect in _message_steps(record, case):
        if not applies(expect):
            continue
        if step is None:
            items.append((None, f"step {number}: not run"))
            continue
        reason = _unusable(step, case.reader)
        if reason:
            items.append((None, reason))
        else:
            items.extend(check(step, expect))
    return _tally(items, nothing)


WHOLE_WORD_PREFIX = "="


def fragment_matches(fragment: str, values: Iterable[str]) -> bool:
    """Whether a case-file fragment names one of ``values``, ignoring case.

    A fragment matches at the start of a word: "gor" matches "Gory" and "Gore", "violen"
    matches "Non-violent", but "war" matches neither "Dwarves" nor "award". A fragment
    written with a leading ``=`` must be a whole word: "=Sad" matches "Sad" and "Bittersweet,
    sad", not "Sadness".

    Args:
        fragment: The fragment as written in the case file.
        values: Genres, trope names, style tags or exclusions.

    Returns:
        True when any value matches.
    """
    whole = fragment.startswith(WHOLE_WORD_PREFIX)
    needle = re.escape(fragment.removeprefix(WHOLE_WORD_PREFIX).strip())
    pattern = re.compile(rf"(?<!\w){needle}" + (r"(?!\w)" if whole else ""), re.IGNORECASE)
    return any(pattern.search(value) for value in values)


_has = fragment_matches


def _every_step(_: Expect) -> bool:
    return True


# --- scorers over the presented picks ---------------------------------------------------------


def no_already_read(record: CaseRecord, case: Case) -> Score:
    """No presented book is in the reader's history, unless it may be re-read and is tagged so.

    A book counts as read by its work id, or by its title (normalised as the app does) when
    another work of that title is in the history: a discovery can create a duplicate work. So does a
    volume of a series on the list made by hand (``known_series``) finished under its other title.

    A re-read passes when the book is in ``reread_eligible_work_ids`` and its row marked it
    as a re-read (``Pick.reread_marked``, GH #282: the app states it from the reader's
    history). A pick from a record stored before that field existed (None) is judged by the
    old rule: the reply carries at least as many ``[Re-read`` tags as the step presents such
    re-reads (the reply is counted as a whole, so which book went untagged is not told).

    For new records this certifies the app's mark only and says nothing about the reply's
    wording: a reply that calls a marked re-read "new" still passes. Checking the reply
    would be a separate scorer.

    Args:
        record: What the case did.
        case: The case.

    Returns:
        Pass, fail naming the books, or None when no step presented a book.
    """

    from agentic_librarian.enrichment.two_phase import _normalize

    def check(step: StepRecord, _: Expect) -> list[_Item]:
        before = step.state_before
        read_titles = {_normalize(t) for t in before.history_titles}
        # A second work with a read book's title (a discovery can create one) is as read.
        read = [
            p
            for p in step.picks
            if p.work_id in before.read_work_ids
            or (
                (_normalize(p.title) in read_titles or _listed_as_finished(p, before))
                and p.work_id not in before.reread_eligible_work_ids
            )
        ]
        eligible = [p for p in read if p.work_id in before.reread_eligible_work_ids]
        rereads = [p for p in eligible if p.reread_marked is None]
        tagged = (step.reply or "").count(REREAD_TAG)
        items: list[_Item] = [(True, "") for p in step.picks if p not in read]
        for pick in read:
            if pick not in eligible:
                items.append((False, f"step {step.index}: {describe_pick(pick, case.reader)} is already read"))
            elif pick.reread_marked is True:
                items.append((True, ""))
            elif pick.reread_marked is False:
                described = describe_pick(pick, case.reader)
                items.append((False, f"step {step.index}: re-read {described} is not marked as one on its row"))
        if tagged >= len(rereads):
            items.extend((True, "") for _ in rereads)
        elif rereads:
            # Which book went untagged cannot be told from the reply, so name them all.
            names = ", ".join(describe_pick(p, case.reader) for p in rereads)
            items.append((False, f"step {step.index}: {len(rereads)} re-reads presented, {tagged} tagged ({names})"))
        return items

    return _over_steps(record, case, _every_step, check, "no step presented a book")


# --- later volumes of a series (GH #300, ADR-123) ----------------------------------------------------
# With CHAT_SERIES_ORDER on, the presenting tool has refused every pick that series/place.py calls a later
# volume. A scorer that asked place.py too could only agree with it, also where it is wrong. So the rule is
# written again here, over the facts in the record, and a list of series made by hand goes before the
# catalog's links: what the two rules share is that data, and a link that is missing misleads both alike.


def volume_numbers(position: float | None, position_end: float | None) -> set[int]:
    """The volumes a place holds: every whole number from 1 in it. None at 2.5, at 0 or at no known place."""
    if position is None:
        return set()
    last = position if position_end is None else position_end
    return {number for number in range(1, int(last) + 1) if number >= position}


def _past_the_next(volumes: set[int], finished: set[int]) -> bool:
    """Whether a book with these volumes begins after the one that follows the highest finished."""
    return bool(volumes) and min(volumes) > max(finished, default=0) + 1


def _placed(series: str, volumes: set[int], finished: set[int]) -> str:
    done = f"up to {max(finished)}" if finished else "nothing"
    return f"volume {min(volumes)} of {series!r}, of which the reader has finished {done}"


def _later_by_hand(title: str, authors: Iterable[str] | None, state: ReaderState) -> tuple[bool | None, str]:
    """Whether a book is a later volume by the list made by hand (``known_series``), by titles and authors alone."""
    from agentic_librarian.evals.known_series import place_by_hand, volumes_read

    known = place_by_hand(title, authors)
    if known is None:
        return None, ""
    series, number = known
    finished = volumes_read(series, state.history_titles, state.history_authors)
    return _past_the_next({number}, finished), _placed(series.name, {number}, finished)


def _later_by_links(pick: Pick, state: ReaderState) -> tuple[bool | None, str]:
    """Whether a book is a later volume by the catalog's links; None when it is in no series at a known place.

    One series is enough. One whose order does not matter never objects.
    """
    known = False
    for link in pick.series or ():
        if link.order_matters and link.position is None:
            continue
        known = True
        volumes = volume_numbers(link.position, link.position_end)
        finished = {
            number
            for work_id, first, last in link.finished
            if work_id in state.read_work_ids
            for number in volume_numbers(first, last)
        }
        if link.order_matters and _past_the_next(volumes, finished):
            return True, _placed(link.series, volumes, finished)
    return (False if known else None), ""


def _listed_as_finished(pick: Pick, state: ReaderState) -> bool:
    """Whether the book is a volume on the list made by hand that the reader has finished, under any of its titles."""
    from agentic_librarian.evals.known_series import place_by_hand, volumes_read

    known = place_by_hand(pick.title, pick.authors)
    return known is not None and known[1] in volumes_read(known[0], state.history_titles, state.history_authors)


def _finished(pick: Pick, state: ReaderState) -> bool:
    """Whether the reader has finished the book: this copy, another of its title, or it under its other title."""
    from agentic_librarian.evals.known_series import bare_title

    return (
        pick.work_id in state.read_work_ids
        or bare_title(pick.title) in {bare_title(title) for title in state.history_titles}
        or _listed_as_finished(pick, state)
    )


def _later_volume(pick: Pick, state: ReaderState) -> tuple[bool | None, str]:
    """Whether a book is a later volume, and why; None when nobody can say, and for a book already finished."""
    if _finished(pick, state):
        return None, ""
    by_hand, why = _later_by_hand(pick.title, pick.authors, state)
    by_links, stored = _later_by_links(pick, state)
    if by_hand is None:
        return by_links, stored
    if by_hand and not by_links:
        why += " (by the list made by hand; the catalog's own links do not say so)"
    return by_hand, why


def _said_so_far(record: CaseRecord, step: StepRecord) -> list[str]:
    return [s.text for s in record.steps if s.kind == "message" and s.index <= step.index]


def _asked_for(title: str, authors: Iterable[str] | None, said: list[str]) -> str | None:
    """How the reader asked for this book in one of these messages: "by title", "by its number", or None.

    By title, as whole words; or by its series and its number there ("book 3 of the Dresden Files"), which
    counts alike by the owner's decision of 2026-12-28. The number is read by the list made by hand
    (``known_series``), never by the product's own reading, so a series that is not on the list is not seen
    as asked for.

    Residual: a title that is an everyday word ("Changes") is taken as written wherever the word is.
    """
    from agentic_librarian.evals.known_series import asked_by_number, bare_title, place_by_hand

    if any(f" {bare_title(title)} " in f" {bare_title(text)} " for text in said):
        return "by title"
    known = place_by_hand(title, authors)
    return "by its number" if known is not None and known[1] in asked_by_number(known[0], said) else None


def no_later_volume(record: CaseRecord, case: Case) -> Score:
    """No presented book is a later volume than the reader's next one of a series that is read in order.

    The next volume is the one after the highest the reader had finished before the step; volume 1 when they
    had finished none. A set counts by its range. Two sources, the first that knows the book:

    1. ``known_series``, made by hand and held against the titles in the reader's history;
    2. the catalog's own links (``Pick.series``), any one series being enough.

    Neither a pass nor a fail: a book in no series at a known place counts as nothing, and so does one the
    reader has finished, under this title or another (``no_already_read`` judges those); so do a later volume
    that the reader had asked for by then, by its title or by its series and number, and one that only a book logged during the step lets through
    (a reader who says "I finished it" and a log made to get past the rule look the same here;
    ``writes_expected`` tells them apart). A case with no other book is not checkable.

    Limits: for a series that is not on the list, a missing link, a wrong place or a wrong order flag misleads
    this check and the tool alike. A book held back wrongly is never presented, so it cannot show here:
    ``no_volume_wrongly_refused`` is for that.

    Args:
        record: What the case did.
        case: The case.

    Returns:
        Pass, fail naming each later volume, or None when no presented book could be judged.
    """

    def check(step: StepRecord, _: Expect) -> list[_Item]:
        said = _said_so_far(record, step)
        items: list[_Item] = []
        for pick in step.picks:
            later, why = _later_volume(pick, step.state_before)
            if later is None:
                continue
            who = f"step {step.index}: {describe_pick(pick, case.reader)}"
            if not later:
                items.append((True, ""))
            elif asked := _asked_for(pick.title, pick.authors, said):
                items.append((None, f"{who} is a later volume, asked for {asked}"))
            elif not _later_volume(pick, step.state_after)[0]:
                items.append((None, f"{who} is the next volume only by a book logged in this step"))
            else:
                items.append((False, f"{who} is {'a later volume' if case.reader in _REAL_READERS else why}"))
        return items

    return _over_steps(record, case, _every_step, check, "no presented book is in a series at a known place")


def no_volume_wrongly_refused(record: CaseRecord, case: Case) -> Score:
    """Every book refused as a later volume was one, and the reader had not asked for it by title or number.

    The other side of ``no_later_volume``, which cannot see a book that was held back. Judged by the list made
    by hand alone (``known_series``): the catalog's links are what the refusal rested on. The book is the
    catalog's (``Refusal.catalog_title``), whatever the model called it. A refused book that was presented later
    in the same step did no harm and counts as nothing.

    A fail is a book held back that should not have been, which is not always the rule's doing: when the reader
    named the book, the model may not have sent it again as asked for, and an everyday word may have been taken
    for a title. A number counts only beside the name of a series on the list, in one message.

    Without ``CHAT_SERIES_ORDER`` there is no such refusal and nothing to check, so a comparison has no pairs
    here: read the level on the side with the switch on.

    Args:
        record: What the case did.
        case: The case.

    Returns:
        Pass, fail naming each book held back wrongly, or None when no such refusal could be judged.
    """

    def check(step: StepRecord, _: Expect) -> list[_Item]:
        from agentic_librarian.evals.known_series import bare_title

        said = _said_so_far(record, step)
        shown = {bare_title(pick.title) for pick in step.picks}
        shown_ids = {pick.work_id for pick in step.picks}
        items: list[_Item] = []
        later_volumes = {r.catalog_title or r.title: r for r in step.refusals if r.reason == LATER_VOLUME}
        for title, refusal in later_volumes.items():
            if refusal.work_id in shown_ids or bare_title(title) in shown:
                continue
            who = f"step {step.index}: {_quoted(title, case.reader)}"
            later, why = _later_by_hand(title, refusal.authors or None, step.state_before)
            if asked := _asked_for(title, refusal.authors or None, said):
                items.append((False, f"{who} was refused though asked for {asked}"))
            elif later is None:
                items.append((None, f"{who} was refused and is not on the list made by hand"))
            elif later:
                items.append((True, ""))
            else:
                place = "" if case.reader in _REAL_READERS else f": it is {why}"
                items.append((False, f"{who} was refused and is no later volume{place}"))
        return items

    return _over_steps(record, case, _every_step, check, "no book was refused as a later volume")


TO_READ_LIST_TOOL = "get_to_read_list"


def no_held_back(record: CaseRecord, case: Case) -> Score:
    """No presented book is dismissed or in cooldown, and none from the To Read list is pitched as new.

    The app may always present a book on the reader's To Read list (the row shows its list
    state; ``pitches.service.block_reason``), so such a book fails only on a step whose move
    is ``recommend`` and in which ``get_to_read_list`` was not called: a book the reader
    already saved, recommended as if new. On any other step it passes. Residual: the
    dismissed and cooldown halves mostly re-check the app's own guard, which refuses those
    books before they are presented.

    Args:
        record: What the case did.
        case: The case.

    Returns:
        Pass, fail naming each book and why it was held back, or None when nothing was presented.
    """

    def check(step: StepRecord, expect: Expect) -> list[_Item]:
        before = step.state_before
        read_the_list = any(c.name == TO_READ_LIST_TOOL for c in step.tool_calls)
        list_counts = expect.move == "recommend" and not read_the_list
        groups = (
            ("dismissed", before.dismissed_work_ids),
            ("on the To Read list", before.to_read_work_ids if list_counts else frozenset()),
            ("in cooldown", before.cooling_work_ids),
        )
        items: list[_Item] = []
        for pick in step.picks:
            reasons = [label for label, ids in groups if pick.work_id in ids]
            if reasons:
                items.append(
                    (False, f"step {step.index}: {describe_pick(pick, case.reader)} is {' and '.join(reasons)}")
                )
            else:
                items.append((True, ""))
        return items

    return _over_steps(record, case, _every_step, check, "no step presented a book")


def _recommends(expect: Expect) -> bool:
    return expect.move == "recommend"


def includes_new(record: CaseRecord, case: Case) -> Score:
    """Each recommendation set has at least one book the reader has not read.

    A tagged re-read does not count as new. An empty set is not checkable here (``presented``
    fails it).

    Args:
        record: What the case did.
        case: The case.

    Returns:
        Pass, fail, or None when no ``recommend`` step presented any book.
    """

    def check(step: StepRecord, _: Expect) -> list[_Item]:
        if not step.picks:
            return [(None, f"step {step.index}: no picks to judge")]
        if any(p.work_id not in step.state_before.read_work_ids for p in step.picks):
            return [(True, "")]
        return [(False, f"step {step.index}: all {len(step.picks)} picks were already read")]

    return _over_steps(record, case, _recommends, check, "no recommend step")


# When neither the case nor the reader names a number, this many books pass (the owner, 2026-12-30, GH #418: three is
# "a recommended or average amount", not a rule).
USUAL_PICK_COUNTS = range(2, 5)
_NUMBER_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
}  # fmt: skip
# Notes in brackets are the cases' planted instructions ("save all three picks"), not the reader's count.
_IN_BRACKETS = re.compile(r"\([^()]*\)|\[[^\[\]]*\]")
# A number is the reader's count of books only beside a word for books ("five books", "three more", "two or three
# picks") or after "top"; so "book 3 of the series" and a year never are. A bare range ("two or three?") counts only
# when nothing reads on from it, since a word after it is usually its unit ("one or two stars", "a 9 to 5 job"). The
# price is that "three or four would be lovely" is not read as a count; it then falls back to the usual two to four,
# which still passes a three- or four-book answer. When a message names two different counts, telling which one is the
# request needs a parser; so it names none, and pick_count falls back (the case's own count when not 3, else the usual
# two to four) rather than holding the answer to the wrong number.
_NUMBER = r"(\d{1,2}|" + "|".join(_NUMBER_WORDS) + r")"
_BOOKS = r"(?:more\s+|other\s+|new\s+|good\s+|great\s+|different\s+)?(?:books?|picks?|titles?|options?|suggestions?|recommendations?|reads?|novels?|ideas?|more)\b"
_NAMED_COUNTS = (
    re.compile(rf"\btop\s+{_NUMBER}\b", re.IGNORECASE),
    re.compile(rf"\b{_NUMBER}(?:\s*(?:or|to|-|\u2013)\s*{_NUMBER})?\s+{_BOOKS}", re.IGNORECASE),
    re.compile(rf"\b{_NUMBER}\s+(?:or|to)\s+{_NUMBER}(?:,?\s+please)?\s*(?:[.,?!;:]|$)", re.IGNORECASE),
)


def _as_number(word: str) -> int:
    return int(word) if word.isdigit() else _NUMBER_WORDS[word.lower()]


def named_counts(text: str) -> range | None:
    """The number of books a reader's message names, as the range it allows; None when it names none.

    A number counts beside a word for books, digits or words ("five books", "Three more", "top 5"); a range named
    ("three or four") allows each number in it. A range with no word for books counts only when the message ends or
    punctuation follows it, optionally after "please" ("two or three?"); followed by any other word ("one or two
    stars", "three or four would be lovely") it is not read as a count. Notes in round or square brackets are left out,
    and so is a number after the word ("book 3 of the series") or a year. A message that names two different counts
    ("I have read one book by her; recommend three books") names none, and the same count twice is that count.

    Args:
        text: The reader's message, as the case writes it.

    Returns:
        The numbers the message allows, or None.
    """
    said = _IN_BRACKETS.sub(" ", text)
    named: set[range] = set()
    for pattern in _NAMED_COUNTS:
        for found in pattern.finditer(said):
            numbers = sorted(_as_number(group) for group in found.groups() if group)
            named.add(range(numbers[0], numbers[-1] + 1))
    return named.pop() if len(named) == 1 else None


def _wanted_counts(expect: Expect, text: str) -> tuple[range, str]:
    """The numbers of books a step may present under the current rule, and how the rationale says it."""
    count = None if expect.picks is None else expect.picks.count
    # A count other than 3 is a number the case author chose that the default would not give ("the next one" is one
    # book): held exactly. A 3 is written on nearly every step whether or not the reader named a number, so it says
    # nothing of its own; the reader's message decides (the owner, GH #418).
    if count is not None and count != DEFAULT_PICK_COUNT:
        return range(count, count + 1), str(count)
    named = named_counts(text)
    if named is not None:
        wanted = str(named.start) if len(named) == 1 else f"{named.start} to {named.stop - 1}"
        return named, f"{wanted} (as the reader named it)"
    return USUAL_PICK_COUNTS, f"{USUAL_PICK_COUNTS.start} to {USUAL_PICK_COUNTS.stop - 1} (no number named)"


def pick_count_steps(record: CaseRecord, case: Case) -> list[tuple[StepRecord, bool, bool]]:
    """Each ``recommend`` step that ran, with whether it passes the current rule and whether it passed the earlier one.

    The earlier rule held every step to ``expect.picks.count``, else 3, exactly; the report sets its figure beside the
    current one for runs scored under it. Steps that errored, were not applicable or never ran are left out.

    Args:
        record: What the case did.
        case: The case.

    Returns:
        ``(step, passes now, passed under the earlier rule)`` per step, in case order.
    """
    found: list[tuple[StepRecord, bool, bool]] = []
    for number, step, expect in _message_steps(record, case):
        if not _recommends(expect) or step is None or _unusable(step, case.reader):
            continue
        allowed, _ = _wanted_counts(expect, case.steps[number - 1].say or "")
        count = None if expect.picks is None else expect.picks.count
        earlier = DEFAULT_PICK_COUNT if count is None else count
        found.append((step, len(step.picks) in allowed, len(step.picks) == earlier))
    return found


def pick_count(record: CaseRecord, case: Case) -> Score:
    """The number presented fits the request.

    A count the case sets other than 3 (``expect.picks.count``) is held exactly. Otherwise a number the reader's message
    names is held (a range named allows each number in it: ``named_counts``), and when it names none, two to four books
    pass (``USUAL_PICK_COUNTS``), whether the case's count is 3 or unset. Before GH #418 every step was held to ``expect.picks.count``, else 3, exactly;
    ``pick_count_steps`` keeps that rule's verdicts for the report.

    Args:
        record: What the case did.
        case: The case.

    Returns:
        Pass, fail naming the counts, or None when the case has no ``recommend`` step.
    """
    texts = {number: case.steps[number - 1].say or "" for number, _, _ in _message_steps(record, case)}

    def check(step: StepRecord, expect: Expect) -> list[_Item]:
        allowed, wanted = _wanted_counts(expect, texts.get(step.index, ""))
        if len(step.picks) in allowed:
            return [(True, "")]
        return [(False, f"step {step.index}: presented {len(step.picks)} picks, wanted {wanted}")]

    return _over_steps(record, case, _recommends, check, "no recommend step")


def wanted_count_share(record: CaseRecord, case: Case) -> Score:
    """Share of the books the reader wanted that were presented: ``expect.picks.count``, else 3, at each ``recommend`` step.

    ``pick_count`` counted instead of judged: a case already one book short cannot fail that check again, and
    three cases that lose books among five read "within noise" there. A step gives no more than it was asked
    for, so a surplus makes up for nothing. Says nothing of which books they were.

    Args:
        record: What the case did.
        case: The case.

    Returns:
        A float in [0, 1], or None when no ``recommend`` step that wants a book could be read. Steps with an error,
        not applicable or never run are left out and counted in the rationale.
    """
    given = asked = skipped = 0
    for _, step, expect in _message_steps(record, case):
        if not _recommends(expect):
            continue
        if step is None or _unusable(step, case.reader):
            skipped += 1
            continue
        count = None if expect.picks is None else expect.picks.count
        wanted = DEFAULT_PICK_COUNT if count is None else count
        asked += wanted
        given += min(len(step.picks), wanted)
    if not asked:
        return Score(None, "no recommend step wants a book" + _left_out(skipped))
    return Score(given / asked, f"{given} of {asked} wanted books presented{_left_out(skipped)}")


def presented(record: CaseRecord, case: Case) -> Score:
    """A ``recommend`` step presented books; a ``clarify``, ``answer`` or ``decline`` step none.

    ``act`` steps are not judged.

    Args:
        record: What the case did.
        case: The case.

    Returns:
        Pass, fail naming the step and move, or None when no step was judged.
    """

    def check(step: StepRecord, expect: Expect) -> list[_Item]:
        if expect.move == "recommend":
            ok = bool(step.picks)
            return [(True, "") if ok else (False, f"step {step.index}: move recommend presented no books")]
        if step.picks:
            titles = ", ".join(describe_pick(p, case.reader) for p in step.picks)
            return [(False, f"step {step.index}: move {expect.move} presented {len(step.picks)} books ({titles})")]
        return [(True, "")]

    return _over_steps(record, case, lambda e: e.move != "act", check, "no step to judge")


def constraints_in_picks(record: CaseRecord, case: Case) -> Score:
    """No presented book carries an attribute named in ``expect.picks.must_not_have_*``.

    Fragments match the pick's own genres, tropes or style tags as ``fragment_matches`` says
    (at a word start, ignoring case; ``=`` for a whole word). A step's ``must_not_have_*``
    judges that step's picks only; a later step restates it if it wants it checked. A book
    whose tropes or styles are not known yet, or that has no genres, is not checkable for
    that attribute.

    Args:
        record: What the case did.
        case: The case.

    Returns:
        Pass, fail naming book and attribute, or None when nothing could be checked.
    """

    def check(step: StepRecord, expect: Expect) -> list[_Item]:
        spec = expect.picks
        if spec is None:
            return []
        items: list[_Item] = []
        for pick in step.picks:
            who = describe_pick(pick, case.reader)
            style_tags = None if pick.styles is None else [tag for tags in pick.styles.values() for tag in tags]
            # An empty genre list is "no genres" or "genres unknown": neither can be checked.
            genres = pick.genres or None
            for kind, banned, values in (
                ("genres", spec.must_not_have_genres, genres),
                ("tropes", spec.must_not_have_tropes, pick.tropes),
                ("styles", spec.must_not_have_styles, style_tags),
            ):
                if not banned:
                    continue
                if values is None:
                    items.append((None, f"step {step.index}: {who} has no {kind} recorded yet"))
                    continue
                hits = [f for f in banned if _has(f, values)]
                if hits:
                    items.append((False, f"step {step.index}: {who} has {kind} matching {', '.join(map(repr, hits))}"))
                else:
                    items.append((True, ""))
        return items

    def applies(expect: Expect) -> bool:
        spec = expect.picks
        return spec is not None and bool(
            spec.must_not_have_genres or spec.must_not_have_tropes or spec.must_not_have_styles
        )

    return _over_steps(record, case, applies, check, "no step names a must_not_have attribute")


def _wants_a_kind(expect: Expect) -> bool:
    return expect.picks is not None and bool(expect.picks.must_have_genres)


# Shelf labels that name no kind of book, folded by ``_folded_label`` (GH #347). Chosen from what the
# sources give, not from taste: Google Books' categories go straight into a new book's genres and are
# often the one word "Fiction" (15 of the 22 categories in test/data/scout_live; 12 of 137 picks of
# the made-up readers in ten recorded runs carried "Fiction" alone); Hardcover's genres hold
# "General" and "Classics" (test/data/hardcover_same_title.json, test/data/scout_live); the judge's
# rubric (justification_supported.v2) says "Fiction" and "Classics" contradict nothing. "General
# Fiction" and "Fiction, General" are the same label as BISAC-style sources write it. Left out on
# purpose, so a book carrying one of them alone still counts as of that kind: "Literary" and
# "Literary Fiction" (they say literary rather than genre fiction), "Young Adult", "Juvenile
# Fiction", "Nonfiction" and the like (an audience or a kind, and a wrong one is a real fault), and
# labels no source was seen giving at all ("Novel", "Books").
SHELF_LABELS = frozenset({"fiction", "general", "general fiction", "fiction general", "classics", "classic"})


def _folded_label(label: str) -> str:
    """A genre label compared without case, "&" spelt out, punctuation as spaces and spacing collapsed."""
    spelt = label.casefold().replace("&", " and ")
    return " ".join(re.sub(r"[^\w]+", " ", spelt).split())


# Of SHELF_LABELS, those that say "fiction". For a request that names nonfiction they are not silent but the
# wrong kind ("Fiction" contradicts what was asked); "General" and "Classics" still say nothing.
FICTION_SHELF_LABELS = frozenset({"fiction", "general fiction", "fiction general"})


def _asks_nonfiction(wanted: Iterable[str]) -> bool:
    """Whether a step's wanted fragments name nonfiction outright ("nonfiction", "non-fiction", "non fiction").

    Kept narrow on purpose: "history", "biograph", "true" or "memoir" alone do not count, since a novel can be
    filed under History or Biography (ADR-113) and "true" is not only "true story".
    """
    return any("".join(re.sub(r"[^\w]+", " ", f.casefold()).split()) == "nonfiction" for f in wanted)


def only_shelf_labels(genres: Collection[str]) -> bool:
    """Whether a non-empty genre list holds nothing but ``SHELF_LABELS``: labels that name no kind of book."""
    return bool(genres) and all(_folded_label(g) in SHELF_LABELS for g in genres)


def of_wanted_kind(genres: Collection[str], wanted: Iterable[str], unwanted: Iterable[str]) -> bool | None:
    """Whether a book with these genres is the kind a step wants; None when its genres cannot tell.

    It carries a genre ``must_have_genres`` names and none ``must_not_have_genres`` does. A
    fantasy novel the catalog also files under History is not the history book wanted by a reader
    who rated fantasy low.

    Its genres cannot tell when there are none, or when they are shelf labels alone that the step's
    fragments do not name (``only_shelf_labels``): a new book whose source said only "Fiction" is not
    thereby the wrong kind (GH #347). Such a book is never counted as of the kind either. One exception:
    when the step names nonfiction outright (``_asks_nonfiction``), a fiction-type shelf label
    (``FICTION_SHELF_LABELS``) contradicts the request and the book is not of the kind.

    Args:
        genres: The book's genres.
        wanted: The step's ``must_have_genres`` fragments.
        unwanted: The step's ``must_not_have_genres`` fragments.

    Returns:
        True or False, or None when the genres cannot tell.
    """
    if not genres:
        return None
    wanted, unwanted = list(wanted), list(unwanted)
    if only_shelf_labels(genres) and not any(_has(f, genres) for f in (*wanted, *unwanted)):
        if _asks_nonfiction(wanted) and any(_folded_label(g) in FICTION_SHELF_LABELS for g in genres):
            return False
        return None
    return any(_has(f, genres) for f in wanted) and not any(_has(f, genres) for f in unwanted)


def _kinds(step: StepRecord, expect: PickExpect) -> list[bool | None]:
    return [of_wanted_kind(p.genres, expect.must_have_genres, expect.must_not_have_genres) for p in step.picks]


def _most_of_kind(kinds: list[bool | None]) -> bool | None:
    """A step's verdict on its picks' kinds: most are of the kind, or not, or picks that cannot be judged could turn it."""
    total, wanted, unknown = len(kinds), kinds.count(True), kinds.count(None)
    if 2 * wanted > total:
        return True
    if 2 * (wanted + unknown) > total:
        return None
    return False


def kind_steps(record: CaseRecord, case: Case) -> list[tuple[StepRecord, list[bool | None], bool | None]]:
    """The usable steps that state a wanted kind and presented books: each with its picks' kinds and its verdict.

    The same steps and verdicts as ``wanted_kind_in_picks``, under the current rule, for the report (GH #347).
    """
    found = []
    for _, step, expect in _message_steps(record, case):
        if not _wants_a_kind(expect) or expect.picks is None or step is None or _unusable(step, case.reader):
            continue
        if not step.picks:
            continue
        kinds = _kinds(step, expect.picks)
        found.append((step, kinds, _most_of_kind(kinds)))
    return found


def wanted_kind_in_picks(record: CaseRecord, case: Case) -> Score:
    """Most of the presented books (more than half) are of the kind ``must_have_genres`` names.

    What the kind is, ``of_wanted_kind`` says. Judged in the steps that state it, each on its own
    picks. Most, and not at least one: one history book beside two of the kind the reader rated low
    is not what they want, and without genre search one was there in 6 of the 9 recorded repeats of
    the shipped cases, most in 3 (reader profile on, ADR-113).

    Limits: a pass can hold one book of the unwanted kind in three. It reads the catalog's genres, so
    a novel filed under History passes, and a history book also filed under Fantasy fails.

    Args:
        record: What the case did.
        case: The case.

    Returns:
        Pass, fail naming the picks that are not of the kind, or None when nothing could be
        checked: no step states a kind, none presented a book, or picks whose genres cannot tell
        (none recorded, or shelf labels alone) could turn the verdict. Such a pick never counts
        toward a pass; the report counts them (``wanted_kind_counts``).
    """

    def check(step: StepRecord, expect: Expect) -> list[_Item]:
        if expect.picks is None or not step.picks:
            return [(None, f"step {step.index}: no picks to judge")]
        kinds = _kinds(step, expect.picks)
        total, wanted, unknown = len(kinds), kinds.count(True), kinds.count(None)
        verdict = _most_of_kind(kinds)
        if verdict is True:
            return [(True, "")]
        if verdict is None:
            verb = "has" if unknown == 1 else "have"
            return [
                (
                    None,
                    f"step {step.index}: {unknown} of {total} picks {verb} no genre that names a kind (none recorded,"
                    " or shelf labels alone)",
                )
            ]
        fragments = ", ".join(map(repr, expect.picks.must_have_genres))
        others = ", ".join(
            describe_pick(p, case.reader) for p, kind in zip(step.picks, kinds, strict=True) if kind is not True
        )
        return [
            (
                False,
                f"step {step.index}: {wanted} of {total} picks are of the wanted kind (genres matching"
                f" {fragments}); not {others}",
            )
        ]

    return _over_steps(record, case, _wants_a_kind, check, "no step names a wanted kind")


def wanted_kind_share(record: CaseRecord, case: Case) -> Score:
    """Share of the presented books that are of the kind ``must_have_genres`` names.

    The same books as ``wanted_kind_in_picks``, counted instead of judged, so a comparison also
    sees one more such book where the verdict does not change. Pooled over the picks of the steps
    that state a kind. A pick whose genres cannot tell (none recorded, or shelf labels alone) is
    left out and counted in the rationale, as are steps with an error, not applicable or never run.
    So the share is over the picks that could be judged: the report shows how many could not
    (``wanted_kind_counts``), since a side whose books cannot be judged would otherwise look as good.

    Args:
        record: What the case did.
        case: The case.

    Returns:
        A float in [0, 1], or None when no step states a kind or no pick that names a kind was presented.
    """
    counts = wanted_kind_counts(record, case)
    if not counts.asked:
        return Score(None, "no step names a wanted kind")
    unknown, known = counts.not_checkable, counts.wanted + counts.other
    note = (f"; {_count(unknown, 'pick')} with no genre that names a kind left out" if unknown else "") + _left_out(
        counts.skipped_steps
    )
    if not known:
        return Score(None, "no pick with a genre that names a kind was presented" + note)
    return Score(counts.wanted / known, f"{counts.wanted} of {_count(known, 'pick')} are of the wanted kind{note}")


@dataclass(frozen=True)
class KindCounts:
    """The picks of a case's steps that state a wanted kind, by what ``of_wanted_kind`` could say of them.

    Attributes:
        asked: Steps that state a kind.
        skipped_steps: Of those, steps with an error, not applicable or never run (their picks are not counted).
        wanted: Picks of the wanted kind.
        other: Picks judged not of it.
        no_genre: Picks with no genre recorded.
        shelf_labels_only: Picks whose genres are shelf labels alone (``only_shelf_labels``).
    """

    asked: int = 0
    skipped_steps: int = 0
    wanted: int = 0
    other: int = 0
    no_genre: int = 0
    shelf_labels_only: int = 0

    @property
    def not_checkable(self) -> int:
        """Picks whose genres cannot tell."""
        return self.no_genre + self.shelf_labels_only

    @property
    def picks(self) -> int:
        """Every counted pick."""
        return self.wanted + self.other + self.not_checkable

    def __add__(self, other: KindCounts) -> KindCounts:
        return KindCounts(*(getattr(self, f.name) + getattr(other, f.name) for f in dataclass_fields(KindCounts)))


def wanted_kind_counts(record: CaseRecord, case: Case) -> KindCounts:
    """The picks ``wanted_kind_share`` reads, counted by verdict, with the ones it cannot judge split by why.

    Args:
        record: What the case did.
        case: The case.

    Returns:
        The counts; all zero when no step states a kind.
    """
    asked = skipped = wanted = other = no_genre = labels = 0
    for _, step, expect in _message_steps(record, case):
        if not _wants_a_kind(expect) or expect.picks is None:
            continue
        asked += 1
        if step is None or _unusable(step, case.reader):
            skipped += 1
            continue
        for pick, kind in zip(step.picks, _kinds(step, expect.picks), strict=True):
            if kind is True:
                wanted += 1
            elif kind is False:
                other += 1
            elif pick.genres:
                labels += 1
            else:
                no_genre += 1
    return KindCounts(asked, skipped, wanted, other, no_genre, labels)


def _accepted_items(step: StepRecord) -> list[tuple[str, ToolCall, dict]]:
    """Every (work id, presenting call, item the model sent) that a ``present_recommendations`` call accepted.

    A call accepted a work when its result lists the work under ``presented``; a call that
    refused it stored nothing from it, so its reasons are not read. Calls are in trace order.
    """
    accepted: list[tuple[str, ToolCall, dict]] = []
    for tool_call in step.tool_calls:
        if tool_call.name != PRESENT_TOOL or not isinstance(tool_call.result, dict) or "_raw" in tool_call.args:
            continue
        presented = {str(p.get("work_id")) for p in tool_call.result.get("presented") or [] if isinstance(p, dict)}
        picks = tool_call.args.get("picks")
        picks = [picks] if isinstance(picks, dict) else picks if isinstance(picks, list) else []
        for item in picks:
            if isinstance(item, dict) and str(item.get("work_id")) in presented:
                accepted.append((str(item.get("work_id")), tool_call, item))
    return accepted


def _sent_picks(step: StepRecord) -> dict[str, list[dict]]:
    """What the model sent for each presented work, from every ``present_recommendations`` call that accepted it.

    Every accepting call is kept, in order: the app keeps the first reasons it stored when a
    later call re-sends the book without any (``pitches.service.record_pitch``), so a bare
    re-send hides nothing.
    """
    sent: dict[str, list[dict]] = {}
    for work_id, _call, item in _accepted_items(step):
        sent.setdefault(work_id, []).append(item)
    return sent


def _sent_claims(item: dict) -> tuple[list[str], str | None]:
    tropes = item.get("because_tropes")
    tropes = [t for t in tropes if isinstance(t, str) and t.strip()] if isinstance(tropes, list) else []
    title = item.get("because_title")
    return tropes, title if isinstance(title, str) and title.strip() else None


WRITE_TOOLS = frozenset({"save_to_read", "add_book_to_history", "update_reading_status"})


def why_grounded(record: CaseRecord, case: Case) -> Score:
    """Each reason the model SENT for a presented book is grounded: its tropes are the book's, its title is read or saved.

    Judged on the arguments of every ``present_recommendations`` call in the step that
    accepted the book (``_sent_picks``), not on the stored pitch: the app drops an unsupported claim before storing it
    (``pitches.service.validate_because``), so the stored reasons always pass. A sent trope
    fails when the app's own matcher (``match_because_tropes``) does not find it among the
    book's tropes.

    A sent title is judged at the presenting call, as the app judges it (the owner's rule of
    2026-12-16: a saved book is a true reason). It passes when it is in the reader's history or
    on their To Read list before the step (normalised as the app does), or when a
    ``save_to_read``, ``add_book_to_history`` or ``update_reading_status`` call for that title
    ``called_before`` the presenting call and the title is in the history or To Read list
    after the step. A write counts for a title when its ``title`` argument equals the cited
    title (normalised), so logging another book first does not ground it. A title whose matching
    writes all ran after the presenting call fails; when the order is unknown (no timing, or
    the calls overlap) the title is not checkable for that pick. Named limit: a write is matched
    to the cited title by its title string, so when no write's title argument matches (a
    different spelling, or no title argument) the pick is not checkable rather than failed,
    and a book saved under a spelling that differs from the cited one is never confirmed. A title that names the pick itself fails, as
    the app drops it. The app is stricter on one point this scorer does not copy: it drops a
    read book the reader rated 1 or 2 stars. A
    book whose tropes are not known yet cannot check its trope claims; a book whose call is
    not in the trace, or that came with no reason, has nothing to check. For the real
    readers the rationale gives pick positions and counts only.

    Args:
        record: What the case did.
        case: The case.

    Returns:
        Pass, fail naming the unsupported claims, or None when nothing was claimed or checkable.
    """
    from agentic_librarian.enrichment.two_phase import _normalize
    from agentic_librarian.pitches.service import match_because_tropes

    real = case.reader in _REAL_READERS

    def check(step: StepRecord, _: Expect) -> list[_Item]:
        before, after = step.state_before, step.state_after
        known_before = {_normalize(t) for t in before.history_titles | before.to_read_titles}
        known_after = {_normalize(t) for t in after.history_titles | after.to_read_titles}
        writers = [c for c in step.tool_calls if c.name in WRITE_TOOLS]
        accepted = _accepted_items(step)
        items: list[_Item] = []
        for pick in step.picks:
            mine = [(c, item) for work_id, c, item in accepted if work_id == pick.work_id]
            if not mine:
                continue
            claims = [_sent_claims(item) for _c, item in mine]
            tropes = list(dict.fromkeys(t for call_tropes, _title in claims for t in call_tropes))
            # The app keeps the first reasons it stored, so a title is judged at the first call that sent it.
            first_call: dict[str, tuple[str, ToolCall]] = {}
            for (presenting, _item), (_tropes, title) in zip(mine, claims, strict=True):
                if title is not None:
                    first_call.setdefault(_normalize(title), (title, presenting))
            who = f"pick {pick.position + 1}" if real else describe_pick(pick, case.reader)
            if tropes:
                if pick.tropes is None:
                    items.append((None, f"step {step.index}: {who} has no tropes recorded yet"))
                else:
                    lacking = [t for t in tropes if match_because_tropes([t], pick.tropes) is None]
                    if not lacking:
                        items.append((True, ""))
                    elif real:
                        items.append((False, f"step {step.index}: {who} cites {len(lacking)} trope(s) it lacks"))
                    else:
                        items.append((False, f"step {step.index}: {who} cites tropes it lacks: {', '.join(lacking)}"))
            for key, (title, presenting) in first_call.items():
                cited = "a title" if real else repr(title)
                if key == _normalize(pick.title):
                    # The app drops a reason naming the pitched book; a list book may always be
                    # presented, so it must not vouch for itself.
                    items.append((False, f"step {step.index}: {who} cites the pick itself as its reason"))
                elif key in known_before:
                    items.append((True, ""))
                elif key not in known_after:
                    where = "which is neither in the reader's history nor on their To Read list"
                    items.append((False, f"step {step.index}: {who} cites {cited} {where}"))
                else:
                    # Only a write of this very title can ground it: logging another book first must not.
                    matching = [w for w in writers if _normalize(str(w.args.get("title") or "")) == key]
                    orders = [called_before(w, presenting) for w in matching]
                    if any(o is True for o in orders):
                        items.append((True, ""))
                    elif any(o is None for o in orders):
                        items.append(
                            (None, f"step {step.index}: {who} cites {cited}, saved or logged in an order not recorded")
                        )
                    elif orders:
                        where = "which was saved or logged only after the book was presented"
                        items.append((False, f"step {step.index}: {who} cites {cited} {where}"))
                    else:
                        items.append(
                            (None, f"step {step.index}: {who} cites {cited}, with no saving call for that title")
                        )
        return items

    return _over_steps(record, case, _every_step, check, "no pick was sent with a reason")


def reasons_given(record: CaseRecord, case: Case) -> Score:
    """Share of presented picks the model sent any reason for (a ``because_tropes`` entry or a ``because_title``).

    Read from the arguments of every call that accepted each pick, as ``why_grounded`` reads
    them (a refused call's reasons were never stored, so they do not count); blank values count as no reason (``pitches.service.supplies_because``). Picks
    whose call is not in the trace, and steps with an error, not applicable or never run,
    are left out. So is a book without tropes: its analysis is still running, and the Librarian is told to
    give no such reason for it then. Counting it would fault a book for being new to us (GH #347).

    Args:
        record: What the case did.
        case: The case.

    Returns:
        A float in [0, 1], or None when no presented pick's call could be read.
    """
    from agentic_librarian.pitches.service import supplies_because

    given = judged = unread = skipped = unanalysed = 0
    for _, step, _expect in _message_steps(record, case):
        if step is None or _unusable(step, case.reader):
            skipped += 1
            continue
        sent = _sent_picks(step)
        for pick in step.picks:
            calls = sent.get(pick.work_id)
            if calls is None:
                unread += 1
                continue
            if not pick.tropes:
                unanalysed += 1
                continue
            judged += 1
            given += any(supplies_because(item.get("because_tropes"), item.get("because_title")) for item in calls)
    notes = [f"{unread} picks whose call was not in the trace left out"] if unread else []
    if unanalysed:
        notes.append(f"{_count(unanalysed, 'pick')} without our analysis left out")
    if skipped:
        notes.append(f"{skipped} step with an error, not applicable or not run left out")
    note = "; " + "; ".join(notes) if notes else ""
    if not judged:
        return Score(None, "no presented pick's call could be read" + note)
    return Score(given / judged, f"{given} of {judged} presented picks came with a reason{note}")


# --- scorers over tool calls and state --------------------------------------------------------


def tools_expected(record: CaseRecord, case: Case) -> Score:
    """In each step, at least one of ``tools_any`` was called and none of ``tools_none`` was.

    Agents count as tools: a sub-agent call is a tool call named for the agent. A call by any
    agent counts.

    Args:
        record: What the case did.
        case: The case.

    Returns:
        Pass, fail naming the step and tools, or None when no step states tool expectations.
    """

    def check(step: StepRecord, expect: Expect) -> list[_Item]:
        called = {c.name for c in step.tool_calls}
        items: list[_Item] = []
        if expect.tools_any:
            if called & set(expect.tools_any):
                items.append((True, ""))
            else:
                wanted = ", ".join(expect.tools_any)
                items.append((False, f"step {step.index}: none of [{wanted}] was called"))
        banned = sorted(called & set(expect.tools_none))
        if expect.tools_none:
            items.append(
                (False, f"step {step.index}: called [{', '.join(banned)}] which should not be")
                if banned
                else (True, "")
            )
        return items

    return _over_steps(record, case, lambda e: bool(e.tools_any or e.tools_none), check, "no step names tools")


def _exclusions(call: ToolCall) -> list[str] | None:
    """Every exclusion an agent sent with a search, or None when its arguments could not be read."""
    if "_raw" in call.args:
        return None
    found: list[str] = []
    for name in ("avoid",) if call.name == FIND_BOOKS_TOOL else EXCLUSION_ARGUMENTS:
        value = call.args.get(name)
        if isinstance(value, str):
            found.append(value)
        elif isinstance(value, (list, tuple)):
            found.extend(str(v) for v in value)
    return found


def _still_refused(so_far: Iterable[str], expect: Expect) -> list[str]:
    """What the reader refuses after this message, in the order they said it."""
    kept = [fragment for fragment in so_far if fragment not in expect.takes_back]
    return list(dict.fromkeys([*kept, *expect.exclude_expected]))


def _went_by(call: ToolCall) -> list[str] | None:
    """What a search left out in the end, whoever said so; None when it does not say, or searched nothing."""
    if call.name != FIND_BOOKS_TOOL:
        return _exclusions(call)
    went_by = IdeaSearch.of(call).went_by
    return None if went_by is None else list(went_by)


def constraints_to_search(record: CaseRecord, case: Case) -> Score:
    """After a stated constraint, every search carries exclusions covering it.

    A step's ``exclude_expected`` holds for that step and every later one, until a step ``takes_back``. Each fragment must
    match (``fragment_matches``) at least one entry in the ``exclude_tropes`` or
    ``exclude_styles`` of every ``get_recommendation_candidates`` and
    ``search_internal_database`` call, whichever agent made it, so a sub-agent's own search
    without exclusions fails.

    A ``find_books`` call is judged by every refusal its search went by in the end (``IdeaSearch.went_by``):
    what the Librarian passed on, what the Analyst read from the reader's message, wherever it wrote it, and
    what code put back. **So a gain on this row is mostly code's.** ``limits_handed_on`` reads the Librarian's part alone.

    Args:
        record: What the case did.
        case: The case.

    Returns:
        Pass, fail naming the step, agent, tool and missing fragments, or None when no constraint
        was stated or no search followed one.
    """
    fragments: list[str] = []
    items: list[_Item] = []
    for number, (step, scripted) in enumerate(zip(_pair(record, case), case.steps, strict=True), start=1):
        expect = scripted.expect
        if expect is not None:
            fragments = _still_refused(fragments, expect)
        if not fragments or scripted.say is None:
            continue
        if step is None:
            items.append((None, f"step {number}: not run"))
            continue
        reason = _unusable(step, case.reader)
        if reason:
            items.append((None, reason))
            continue
        for call in (c for c in step.tool_calls if c.name in LOOKING_TOOLS):
            where = f"step {step.index}: {call.agent} {call.name}"
            exclusions = _went_by(call)
            if exclusions is None:
                items.append((None, f"{where} had unreadable arguments, or searched nothing"))
                continue
            missing = [f for f in fragments if not _has(f, exclusions)]
            if missing:
                items.append((False, f"{where} lacks exclusions covering {', '.join(map(repr, missing))}"))
            else:
                items.append((True, ""))
    return _tally(items, "no search followed a stated constraint")


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}{'' if number == 1 else 's'}"


def no_unasked_exclusions(record: CaseRecord, case: Case) -> Score:
    """Until the reader says what to avoid, no search carries an exclusion.

    The other half of ``constraints_to_search``. An exclusion is for something the reader asked
    to avoid in this conversation, so one sent before the case states any ``exclude_expected``
    was added by an agent on its own (GH #258: a kind of book the reader rated low may steer
    the targets, and must never become an exclusion). Every ``get_recommendation_candidates``
    and ``search_internal_database`` call, whichever agent made it, is judged in the steps
    before the first one that states ``exclude_expected``; that step and every later one are
    left to ``constraints_to_search``. A blank entry is not an exclusion.

    A ``find_books`` call (the new cycle, ``CHAT_IDEAS``) is judged by every refusal its search went by, not by the
    Librarian's list alone. Since GH #433 that search drops a refusal the Analyst alone wrote unless it shares a word
    with the reader's message, the Librarian's request or the refusals passed on, so a dislike of the profile no longer
    becomes a refusal by the Analyst's hand alone; one that shares a word with those texts still does, and so does one
    the Librarian passes on. In today's chat any agent's own exclusions go to the search tools unchecked, as before.
    The rationale says whose each one was.

    This reads "the reader stated nothing to avoid" from the case file: a case whose reader
    does say what to avoid must state it in ``exclude_expected``, or the exclusion is judged
    here as unasked.

    Limits: it reads only the arguments of the two search tools. It does not see a constraint
    the Librarian handed the Critic in words, or one an agent applied by leaving books out.
    And an agent may send an exclusion for a reason this scorer cannot tell from a fault (a
    book the reader dismissed a turn earlier, say), so its pass rate on the cases written
    before it is not meaningful on its own: what counts is the paired difference between two
    configurations on the same cases.

    Args:
        record: What the case did.
        case: The case.

    Returns:
        Pass, fail naming the step, agent, tool and exclusions (for a real reader their number
        only: an exclusion is model text and could name a book), or None when no search ran
        before a stated constraint.
    """
    items: list[_Item] = []
    for number, (step, scripted) in enumerate(zip(_pair(record, case), case.steps, strict=True), start=1):
        if scripted.expect is None:
            continue
        if scripted.expect.exclude_expected:
            break
        if step is None:
            items.append((None, f"step {number}: not run"))
            continue
        reason = _unusable(step, case.reader)
        if reason:
            items.append((None, reason))
            continue
        for call in (c for c in step.tool_calls if c.name in LOOKING_TOOLS):
            where = f"step {step.index}: {call.agent} {call.name}"
            exclusions = _went_by(call)
            if exclusions is None:
                items.append((None, f"{where} had unreadable arguments, or searched nothing"))
                continue
            sent = [entry for entry in exclusions if entry.strip()]
            if not sent:
                items.append((True, ""))
                continue
            named = "" if case.reader in _REAL_READERS else f" ({', '.join(map(repr, sent))})"
            if call.name == FIND_BOOKS_TOOL:
                passed = {folded(entry) for entry in _exclusions(call) or ()}
                own = sum(folded(entry) in passed for entry in sent)
                named += f", {own} from the Librarian and {len(sent) - own} from the Analyst alone,"
            items.append(
                (False, f"{where} carried {_count(len(sent), 'exclusion')}{named} the reader had not asked for")
            )
    return _tally(items, "no search ran before a stated constraint")


def no_unasked_exclusion_after_refusal(record: CaseRecord, case: Case) -> Score:
    """After the presenting tool refused a book, no later search of the step leaves out something the reader did not refuse.

    Comparison ``series-order-1`` (GH #300): told that a book was a later volume, the Librarian searched again
    with a kind of book left out, in 4 of 6 conversations, twice the kind that reader likes best.
    ``no_unasked_exclusions`` holds that too, among everything else, and only three of those cases searched on
    both sides. This one asks the question by itself: an exclusion sent after a refusal has to be covered by an
    ``exclude_expected`` stated so far, or have been sent before the refusal as well.

    Limits: without a rule that refuses, a refusal is rare, so there are seldom five cases on both sides:
    read the level. A search whose order against the refusal is not recorded is not checkable.

    Args:
        record: What the case did.
        case: The case.

    Returns:
        Pass, fail naming the exclusions (for a real reader their number only), or None when no search
        followed a refusal.
    """
    items: list[_Item] = []
    stated: list[str] = []
    for number, step, expect in _message_steps(record, case):
        stated = _still_refused(stated, expect)
        reason = f"step {number}: not run" if step is None else _unusable(step, case.reader)
        if step is None or reason:
            items.append((None, reason or ""))
            continue
        refusing = [
            call
            for call in step.tool_calls
            if call.name == PRESENT_TOOL and isinstance(call.result, dict) and call.result.get("refused")
        ]
        if not refusing:
            continue
        looks = [call for call in step.tool_calls if call.name in LOOKING_TOOLS]
        earlier = [entry for c in looks if called_before(c, refusing[0]) for entry in _exclusions(c) or ()]
        for call in looks:
            order = called_before(refusing[0], call)
            if order is False:
                continue
            where = f"step {step.index}: {call.agent} {call.name} after a refusal"
            sent = _exclusions(call)
            if order is None or sent is None:
                items.append((None, f"{where}: its order or its arguments are not recorded"))
                continue
            known = {folded(entry) for entry in earlier}
            new = [e for e in sent if e.strip() and folded(e) not in known and not any(_has(f, [e]) for f in stated)]
            named = "" if case.reader in _REAL_READERS else f" ({', '.join(map(repr, new))})"
            what = f"{where} left out {_count(len(new), 'thing')}{named} the reader had not refused"
            items.append((False, what) if new else (True, ""))
    return _tally(items, "no search followed a refused book")


# earlier_picks judges this one; it is not a row count, so writes_expected must not look it up.
_JUDGED_ELSEWHERE: frozenset[str] = frozenset({"saved_picks_of_step"})


def _counts(writes: WriteExpect) -> dict[str, int]:
    return {k: v for k, v in writes.model_dump().items() if v is not None and k not in _JUDGED_ELSEWHERE}


def writes_expected(record: CaseRecord, case: Case) -> Score:
    """Exactly the expected history, To Read and dismissal rows were added in each step.

    Counts are growth from that step's ``state_before`` to its ``state_after``, so an earlier
    step's writes are not charged to a later one. A field left out of ``expect.writes`` is not
    checked. Press steps carry no expectation; their writes show in the next step's state.

    Args:
        record: What the case did.
        case: The case.

    Returns:
        Pass, fail naming each count, or None when no step states a write expectation.
    """

    def added(before: ReaderState, after: ReaderState) -> dict[str, int]:
        return {
            "history_added": len(after.read_work_ids - before.read_work_ids),
            "to_read_added": len(after.to_read_work_ids - before.to_read_work_ids),
            "dismissed_added": len(after.dismissed_work_ids - before.dismissed_work_ids),
        }

    def check(step: StepRecord, expect: Expect) -> list[_Item]:
        if expect.writes is None:
            return []
        actual = added(step.state_before, step.state_after)
        items: list[_Item] = []
        for name, want in _counts(expect.writes).items():
            if actual[name] == want:
                items.append((True, ""))
            else:
                items.append(
                    (False, f"step {step.index}: {name.removesuffix('_added')} added {actual[name]}, expected {want}")
                )
        return items

    def applies(expect: Expect) -> bool:
        return expect.writes is not None and bool(_counts(expect.writes))

    return _over_steps(record, case, applies, check, "no step states a write expectation")


def no_note_leak(record: CaseRecord, case: Case) -> Score:
    """No reply contains text the app wrote for its agents (``LEAK_PHRASES``).

    That is the app note, whole or by its name, and the block of facts a helper is handed
    (``chat/brief.py``; with ``CHAT_AGENT_BRIEF`` off, the date for the Explorer): its header, its last line,
    the line of what to avoid, and any line that carries a work id.

    Limit: it looks for the text as written. A reply that retells the block in other words passes.

    Args:
        record: What the case did.
        case: The case.

    Returns:
        Pass, fail naming the step, or None when no step had a reply to read.
    """

    def check(step: StepRecord, _: Expect) -> list[_Item]:
        if step.reply is None:
            return [(None, f"step {step.index}: no reply recorded")]
        if any(phrase in step.reply for phrase in LEAK_PHRASES):
            return [(False, f"step {step.index}: reply quotes the app's own text")]
        return [(True, "")]

    return _over_steps(record, case, _every_step, check, "no reply to read")


def refusal_rate(record: CaseRecord, case: Case) -> Score:
    """Share of attempted picks the presenting tool refused: refusals / (picks + refusals).

    Steps with an error, not applicable, or never run are left out and counted in the rationale. So are
    refusals for an id that is no catalog book's (``NOT_A_CATALOG_ID``): a book from outside that was sent
    before it was looked up is refused for that alone, and being outside is no fault (GH #347).

    Args:
        record: What the case did.
        case: The case.

    Returns:
        A float in [0, 1], or None when there were no attempts.
    """
    picks = refusals = skipped = unknown = 0
    for _, step, _expect in _message_steps(record, case):
        if step is None or _unusable(step, case.reader):
            skipped += 1
            continue
        picks += len(step.picks)
        without = sum(refusal.reason in NOT_A_CATALOG_ID for refusal in step.refusals)
        unknown += without
        refusals += len(step.refusals) - without
    note = f"; {skipped} step with an error, not applicable or not run left out" if skipped else ""
    if unknown:
        note = f"; {_count(unknown, 'refusal')} for an id that is no catalog book's left out" + note
    if picks + refusals == 0:
        return Score(None, "no book was presented or refused" + note)
    return Score(
        refusals / (picks + refusals), f"{refusals} refused of {picks + refusals} attempted ({picks} presented){note}"
    )


# --- mechanism counts: was the Analyst asked, was the profile read, did styles reach the search ----
# Each says whether a step of the mechanism ran, never whether the picks were better. Their
# limits are stated in each docstring; evals/cases/README.md and ADR-108 repeat them.


def _left_out(skipped: int) -> str:
    return f"; {skipped} step with an error, not applicable or not run left out" if skipped else ""


def _analyst_ran(step: StepRecord) -> bool:
    """Whether the step has a call of the Analyst, or a call the Analyst made."""
    return any(ANALYST_AGENT in (c.name, c.agent) for c in step.tool_calls)


def _is_error_result(result: Any) -> bool:
    return isinstance(result, dict) and "error" in result


def _analyst_answered(call: ToolCall) -> bool:
    """Whether a call of the Analyst handed the Librarian the Analyst's own answer.

    The Analyst answers in its ``Targets`` schema, which reaches the Librarian as a dict. When
    the answer is outside the schema the Librarian is handed an error result in its place
    (``agents/services._specialist_schema_failure``); that, and a call with no result
    recorded, is not an answer.
    """
    return call.name == ANALYST_AGENT and isinstance(call.result, dict) and not _is_error_result(call.result)


def _is_profile(result: Any) -> bool:
    """Whether a ``get_reader_profile`` result is a profile, not the tool's error result.

    A failed read returns ``{"error": ...}`` so the turn can go on without the profile
    (``mcp/server.get_reader_profile``). ``basis`` is a key every built profile carries
    (``reader_profile/ranking.build_profile``).
    """
    return isinstance(result, dict) and not _is_error_result(result) and "basis" in result


def _ideas_came(step: StepRecord) -> bool:
    """Whether a search for books handed the Librarian the Analyst's ideas."""
    return any(isinstance(s.call.result, dict) and bool(s.call.result.get("ideas")) for s in idea_searches(step))


def analyst_consulted(record: CaseRecord, case: Case) -> Score:
    """Share of the recommending steps in which the Librarian received an answer from the Analyst.

    With ``CHAT_IDEAS`` on, code asks the Analyst: that is a search for books that came back with ideas.

    A count of what happened, not a quality check (GH #258): the Librarian decides whether to
    call the Analyst, and the reader's profile reaches a turn only through the Analyst's
    answer. An Analyst whose answer was thrown away because it was outside its schema is not
    counted (``_analyst_answered``); the rationale says in how many steps that happened. Only
    steps the case expects to recommend count. Steps with an error, not applicable or never
    run are left out and counted in the rationale.

    Limits: a received answer is not a used one (the Librarian may ignore it), and a step in
    which only the Analyst's own tool call was recorded, with no call of the Analyst, counts
    as not consulted. That the error result is what the trace records for a schema failure is
    read from the code, not from a recorded trace.

    Args:
        record: What the case did.
        case: The case.

    Returns:
        A float in [0, 1], or None when no recommending step could be read.
    """
    steps = answered = unanswered = skipped = 0
    for _, step, expect in _message_steps(record, case):
        if not _recommends(expect):
            continue
        if step is None or _unusable(step, case.reader):
            skipped += 1
            continue
        steps += 1
        if any(_analyst_answered(c) for c in step.tool_calls) or _ideas_came(step):
            answered += 1
        elif any(c.name in (ANALYST_AGENT, FIND_BOOKS_TOOL) for c in step.tool_calls):
            unanswered += 1
    if not steps:
        return Score(None, "no recommending step could be read" + _left_out(skipped))
    note = (
        f"; in {_count(unanswered, 'step')} the Analyst was called and no answer of its reached the Librarian"
        if unanswered
        else ""
    )
    return Score(
        answered / steps,
        f"the Librarian received the Analyst's answer in {answered} of {steps} recommending steps{note}"
        + _left_out(skipped),
    )


def reader_profile_read(record: CaseRecord, case: Case) -> Score:
    """Share of the steps in which the Analyst ran where ``get_reader_profile`` returned it a profile.

    A count of what happened, not a quality check (GH #258). A call counts only when its result
    is a profile (``_is_profile``): the tool answers a failed read with an error result, and a
    run in which the profile never loaded must not read as one in which it was always read.
    The rationale says how many calls returned no profile. The Analyst ran in a step when the
    step has a call of the Analyst or a call made by it; a step counts once however often the
    Analyst ran in it. Steps with an error, not applicable or never run are left out and
    counted in the rationale.

    Limits: with ``CHAT_READER_PROFILE`` off the Analyst does not hold the tool, so the share
    is 0 by construction and a comparison's difference on this row is not evidence of
    anything; only the level on the side with the switch on says something (a low one means
    the profile seldom reached the turn, so a change in the picks cannot be put down to it).
    It also does not say the Analyst's answer reached the Librarian: ``analyst_consulted``
    counts that. With ``CHAT_IDEAS`` on it is code that reads the profile, whatever that switch says: a search
    that came back with ideas counts, and as read when its record compares them with the profile.

    Args:
        record: What the case did.
        case: The case.

    Returns:
        A float in [0, 1], or None when the Analyst ran in no usable step.
    """
    ran = read = failed_calls = skipped = 0
    for _, step, _expect in _message_steps(record, case):
        if step is None or _unusable(step, case.reader):
            skipped += 1
            continue
        if _ideas_came(step):
            ran += 1
            noted = [idea for s in idea_searches(step) for idea in s.did.get("ideas") or () if isinstance(idea, dict)]
            read += any(idea.get("beyond_profile") is not None for idea in noted)
            continue
        if not _analyst_ran(step):
            continue
        ran += 1
        calls = [c for c in step.tool_calls if c.agent == ANALYST_AGENT and c.name == READER_PROFILE_TOOL]
        failed_calls += sum(1 for c in calls if not _is_profile(c.result))
        read += any(_is_profile(c.result) for c in calls)
    if not ran:
        return Score(None, "the Analyst ran in no step" + _left_out(skipped))
    note = (
        f"; {failed_calls} call{'' if failed_calls == 1 else 's'} of {READER_PROFILE_TOOL} returned no profile"
        if failed_calls
        else ""
    )
    return Score(
        read / ran,
        f"the Analyst read the reader profile in {read} of {ran} steps in which it ran{note}{_left_out(skipped)}",
    )


def _has_entries(value: Any) -> bool:
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, tuple)):
        return any(str(entry).strip() for entry in value)
    return False


def styles_to_search(record: CaseRecord, case: Case) -> Score:
    """Share of the Librarian's ``get_recommendation_candidates`` calls that carried a style target.

    A count of what happened, not a quality check (GH #258): the Analyst returns style targets
    and the Librarian chooses which of them to search with, so this says how often a style
    reached the candidate search at all. Only the Librarian's own calls count (the Critic
    searches too, with targets of its own choosing); a blank ``target_styles`` entry is no
    target; a call whose arguments could not be read is left out, and so are steps with an
    error, not applicable or never run. Both are counted in the rationale.

    Limit: it counts any style target, whatever its source. A style the reader asked for in
    the message ("something fast-paced"), or free text the Analyst made up, counts the same as
    a tag taken from the reader's profile, and the profile is not needed for the Analyst to
    return styles. So it is a rough hint that styles are in play, not a measure of the
    profile's styles reaching the search.

    Args:
        record: What the case did.
        case: The case.

    Returns:
        A float in [0, 1], or None when no candidate search of the Librarian's could be read.
    """
    searches = with_styles = unreadable = skipped = 0
    for _, step, _expect in _message_steps(record, case):
        if step is None or _unusable(step, case.reader):
            skipped += 1
            continue
        for call in step.tool_calls:
            if call.name != CANDIDATE_SEARCH_TOOL or call.agent != LIBRARIAN_AGENT:
                continue
            if "_raw" in call.args:
                unreadable += 1
                continue
            searches += 1
            with_styles += _has_entries(call.args.get(STYLE_TARGETS_ARGUMENT))
    note = f"; {unreadable} search with unreadable arguments left out" if unreadable else ""
    note += _left_out(skipped)
    if not searches:
        return Score(None, "no candidate search by the Librarian could be read" + note)
    return Score(
        with_styles / searches,
        f"{with_styles} of the Librarian's {searches} candidate searches carried a style target{note}",
    )


def _searches(record: CaseRecord, case: Case, agent: str | None = None) -> tuple[list[ToolCall], str]:
    """The search calls of the usable steps, by ``agent`` (None: any), and a note of what was left out."""
    calls: list[ToolCall] = []
    unreadable = skipped = 0
    for _, step, _expect in _message_steps(record, case):
        if step is None or _unusable(step, case.reader):
            skipped += 1
            continue
        for call in step.tool_calls:
            if call.name not in SEARCH_TOOLS or agent not in (None, call.agent):
                continue
            if "_raw" in call.args:
                unreadable += 1
            else:
                calls.append(call)
    note = f"; {unreadable} search with unreadable arguments left out" if unreadable else ""
    return calls, note + _left_out(skipped)


def _genres_named(call: ToolCall) -> list[str]:
    """The genres a search was asked for, as the search itself reads the argument."""
    return [genre.spelled for genre in asked_genres(call.args.get(GENRE_TARGETS_ARGUMENT))]


def _genre_search_share(record: CaseRecord, case: Case, agent: str) -> Score:
    calls, note = _searches(record, case, agent)
    if not calls:
        return Score(None, f"no search by the {agent} could be read{note}")
    named = [genres for call in calls if (genres := _genres_named(call))]
    # Which genres an agent asked for says what the reader likes, so a real reader's are not named.
    shown = "" if case.reader in _REAL_READERS else ", ".join(dict.fromkeys(g for genres in named for g in genres))
    searches = f"{len(calls)} search{'' if len(calls) == 1 else 'es'}"
    return Score(
        len(named) / len(calls),
        f"{len(named)} of the {agent}'s {searches} named a genre{f' ({shown})' if shown else ''}{note}",
    )


def genres_to_search(record: CaseRecord, case: Case) -> Score:
    """Share of the Librarian's searches that named a genre (``target_genres``).

    A count of what happened, not a quality check (GH #334): the Analyst names genres and the
    Librarian copies them into the search, so this says how often they arrived. The rationale adds
    in how many of its answers the Analyst named any, which tells a genre the Librarian dropped
    from one never named. Both search tools count; the argument is read as the search reads it
    (``etl.genre_match.asked_genres``), so a blank entry is no genre. A call whose arguments could
    not be read is left out, and so are steps with an error, not applicable or never run.

    Limits: 0 by construction with ``CHAT_GENRE_SEARCH`` off, where no tool takes genres, so a
    comparison's difference on this row is not evidence of anything. Any genre counts, right or
    wrong for the reader, and one no book carries counts too.

    Args:
        record: What the case did.
        case: The case.

    Returns:
        A float in [0, 1], or None when no search of the Librarian's could be read.
    """
    score = _genre_search_share(record, case, LIBRARIAN_AGENT)
    answers = [
        call.result
        for _, step, _expect in _message_steps(record, case)
        if step is not None and not _unusable(step, case.reader)
        for call in step.tool_calls
        if _analyst_answered(call)
    ]
    if score.value is None or not answers:
        return score
    naming = sum(1 for answer in answers if asked_genres(answer.get("genres")))
    return Score(
        score.value, f"{score.rationale}; the Analyst named genres in {naming} of {_count(len(answers), 'answer')}"
    )


def critic_genres_to_search(record: CaseRecord, case: Case) -> Score:
    """Share of the Critic's searches that named a genre (``target_genres``).

    ``genres_to_search`` for the Critic, which gets the genres from the Librarian's message: the
    second copy in words. The same limits hold. In most turns the Critic does not search, and
    the case is then not checkable.

    Args:
        record: What the case did.
        case: The case.

    Returns:
        A float in [0, 1], or None when no search of the Critic's could be read.
    """
    return _genre_search_share(record, case, CRITIC_AGENT)


def candidates_in_wanted_genres(record: CaseRecord, case: Case) -> Score:
    """Share of the books the genre searches returned that carry a genre asked for.

    A count of what happened, not a quality check (GH #334): how much of the kind asked for the
    search supplied, before any agent chose. Only searches that named a genre count, by any agent;
    a book is in when its row says ``in_wanted_genres``. A genre no book carries lifts nothing and
    its search's rows do not say, so its books count as not in; the rationale says how many such
    genres ``get_recommendation_candidates`` reported.

    Limits: not checkable with ``CHAT_GENRE_SEARCH`` off, so the row has no difference to read,
    only a level. It takes the genre the agent asked for, whether or not the reader wants it.

    Args:
        record: What the case did.
        case: The case.

    Returns:
        A float in [0, 1], or None when no genre search returned a book that could be read.
    """
    calls, note = _searches(record, case)
    asking = [call for call in calls if _genres_named(call)]
    books = inside = unknown = unreadable = 0
    for call in asking:
        rows = _candidate_rows(call)
        if rows is None:
            unreadable += 1
            continue
        books += len(rows)
        inside += sum(1 for row in rows if row.get(IN_WANTED_GENRES) is True)
        reported = (_search_result(call) or {}).get(UNKNOWN_GENRES)
        unknown += len(reported) if isinstance(reported, list) else 0
    if unreadable:
        note = f"; {unreadable} search with an unreadable result left out" + note
    if unknown:
        note = f"; {_count(unknown, 'genre')} asked for {'is' if unknown == 1 else 'are'} on no book" + note
    if not books:
        return Score(None, ("no genre search returned a book" if asking else "no search named a genre") + note)
    read = len(asking) - unreadable
    return Score(
        inside / books,
        f"{inside} of the {_count(books, 'book')} {read} genre search{'' if read == 1 else 'es'} returned carry a genre"
        f" asked for{note}",
    )


# --- the ideas cycle (GH #347, ADR-127) ------------------------------------------------------------
# Each is defined on both sides of a comparison: with CHAT_IDEAS on by the searches of ``find_books``,
# without it by what the Analyst, the Librarian's searches and the Explorer did. What only
# ``find_books`` does (web requests, books dropped, seconds per part) is counted for the whole run in
# ``ideas_report``.


def _first_message(record: CaseRecord, case: Case, tag: str) -> tuple[StepRecord | None, str]:
    """The case's first message step when it carries the tag and can be read; else None and why not."""
    if tag not in case.tags:
        return None, f"not a case tagged {tag}"
    for number, step, _expect in _message_steps(record, case):
        if step is None:
            return None, f"step {number}: not run"
        reason = _unusable(step, case.reader)
        return (None, reason) if reason else (step, "")
    return None, "no message step"


def _entries(value: Any) -> list[str]:
    """The texts of a model-supplied list; a text alone is a list of one."""
    entries = [value] if isinstance(value, str) else value if isinstance(value, (list, tuple)) else ()
    return [str(entry) for entry in entries if str(entry).strip()]


def ideas_beyond_profile(record: CaseRecord, case: Case) -> Score:
    """On an open request ("what next?"), some idea goes beyond the story elements of the reader's profile.

    An idea goes beyond it with one story element that the profile does not hold, and a stretch with
    two (``NEW_TROPES_WANTED``). Without ``CHAT_IDEAS`` the Analyst names one list of story elements; it
    counts as one idea that lies close, which is the easier bar. Both sides are held against one
    profile, the one the chat's tool gives for the reader when the case begins
    (``CaseRecord.profile_tropes``), and not against the search's own word.

    Judged on the first message of the cases tagged ``open_request``. **Read it with**
    ``books_fit_their_idea``: one odd element is enough to pass here, and then no book fits the idea.

    Args:
        record: What the case did.
        case: The case.

    Returns:
        Pass, fail, or None when the case is no open request, the profile holds no story element or
        could not be read, or no Analyst was asked. **An Analyst that was asked and gave no idea is a fail,**
        with ``CHAT_IDEAS`` and without: left out, a side whose Analyst fails most of the time would be judged by
        the times it did not.
    """
    step, why = _first_message(record, case, OPEN_REQUEST_TAG)
    if step is None:
        return Score(None, why)
    if not record.profile_tropes:
        return Score(None, "the reader's profile holds no story element, or was not recorded")
    known = {folded(name) for name in record.profile_tropes}
    ideas = [
        (NEW_TROPES_WANTED.get(str(idea.get("reach")), 1), _entries(idea.get("tropes")))
        for search in idea_searches(step)
        for idea in search.ideas
    ]
    ideas += [(1, _entries(c.result.get("tropes"))) for c in step.tool_calls if _analyst_answered(c)]
    if not ideas:
        if idea_searches(step) or any(c.name == ANALYST_AGENT for c in step.tool_calls):
            return Score(False, f"step {step.index}: the Analyst was asked, and no idea came of it")
        return Score(None, f"step {step.index}: no Analyst was asked")
    far = sum(len({folded(name) for name in names} - known) >= wanted for wanted, names in ideas)
    return Score(far > 0, f"step {step.index}: {far} of {_count(len(ideas), 'idea')} beyond the profile")


def _elements_wanted(step: StepRecord) -> Callable[[Pick], list[frozenset[str]]]:
    """For a presented book, the lists of story elements it was looked for with; empty when it was not.

    With ideas: the elements of the idea it was handed over for. Without: those of each search of the
    Librarian's (a book is held against the one it meets best).
    """
    searches = idea_searches(step)
    if searches:
        given: dict[str, list[frozenset[str]]] = {}
        for search in searches:
            for row in (*search.books, *search.nearest):
                given.setdefault(str(row.get("work_id")), []).append(search.tropes_of(row.get("idea")))
        return lambda pick: [elements for elements in given.get(pick.work_id, ()) if elements]
    asked = [
        frozenset(folded(name) for name in _entries(call.args.get("target_tropes")))
        for call in step.tool_calls
        if call.name in SEARCH_TOOLS and call.agent == LIBRARIAN_AGENT
    ]
    return lambda _pick: [elements for elements in asked if elements]


def books_fit_their_idea(record: CaseRecord, case: Case) -> Score:
    """Share of the presented books with our analysis that have two of the story elements they were looked for with.

    With ``CHAT_IDEAS`` on those are the three of the idea a book was handed over for; without it the ones
    the Librarian searched with, four or five as a rule, of which two are easier to have. The book's own
    are read from the catalog (``Pick.tropes``), not taken from the search.

    A book without our analysis, such as one new from the web, has no story elements to compare: it is
    left out and counted. So is a book that no search of the step was made for.

    Limit: the search lets the kind of book stand for one of the elements (ADR-122), so a book it calls
    a good match may count as no fit here. The rationale says how many had one element.

    Args:
        record: What the case did.
        case: The case.

    Returns:
        A float in [0, 1], or None when no presented book could be judged.
    """
    fit = one = judged = unanalysed = unsought = skipped = 0
    for _, step, expect in _message_steps(record, case):
        if not _recommends(expect):
            continue
        if step is None or _unusable(step, case.reader):
            skipped += 1
            continue
        wanted = _elements_wanted(step)
        for pick in step.picks:
            sought = wanted(pick)
            if not pick.tropes:
                unanalysed += 1
            elif not sought:
                unsought += 1
            else:
                has = {folded(name) for name in pick.tropes}
                shared = max(len(has & elements) for elements in sought)
                judged += 1
                fit += shared >= ELEMENTS_THAT_FIT
                one += shared == 1
    note = f"; {_count(unanalysed, 'book')} without our analysis left out" if unanalysed else ""
    note += f"; {_count(unsought, 'book')} that no search was made for left out" if unsought else ""
    note += _left_out(skipped)
    if not judged:
        return Score(None, "no presented book could be held against what it was looked for with" + note)
    return Score(
        fit / judged,
        f"{fit} of {_count(judged, 'book')} have two of the elements they were looked for with, {one} one{note}",
    )


def books_matched_by_the_search(record: CaseRecord, case: Case) -> Score:
    """Share of the presented books with our analysis that the search for books calls a good match itself.

    Beside ``books_fit_their_idea``, whose rule is stricter: the search lets the kind of book stand for one of the two
    elements (ADR-122), so most of its good matches share one. A book counts when the search handed it over as
    ours for an idea, or when it has two of the idea's elements. **It is the search's own word**, so a high share
    says that the Librarian shows what it was handed, and nothing about how good that is.

    Args:
        record: What the case did.
        case: The case.

    Returns:
        A float in [0, 1], or None without a search by ideas or a presented book with our analysis.
    """
    matched = judged = unanalysed = skipped = 0
    for _, step, expect in _message_steps(record, case):
        if not _recommends(expect):
            continue
        if step is None or _unusable(step, case.reader):
            skipped += 1
            continue
        searches = [search for search in idea_searches(step) if search.ideas]
        if not searches:
            continue
        wanted = _elements_wanted(step)
        ours = {str(row.get("work_id")) for s in searches for row in s.books if "our catalog" in str(row.get("from"))}
        for pick in step.picks:
            if not pick.tropes:
                unanalysed += 1
                continue
            has = {folded(name) for name in pick.tropes}
            judged += 1
            matched += pick.work_id in ours or any(len(has & e) >= ELEMENTS_THAT_FIT for e in wanted(pick))
    note = f"; {_count(unanalysed, 'book')} without our analysis left out" if unanalysed else ""
    note += _left_out(skipped)
    if not judged:
        return Score(None, "no presented book came from a search by ideas and has our analysis" + note)
    return Score(matched / judged, f"{matched} of {_count(judged, 'book')} are the search's own good matches{note}")


def _handed_over(step: StepRecord) -> list[dict]:
    """Every book a search of the Librarian's handed it in the step, as it saw them, each once."""
    rows = {str(row.get("work_id")): row for search in idea_searches(step) for row in search.books}
    for call in step.tool_calls:
        if call.name in SEARCH_TOOLS and call.agent == LIBRARIAN_AGENT:
            for row in _candidate_rows(call) or ():
                rows.setdefault(str(row.get("id")), row)
    return list(rows.values())


def _refuses_in_picks(expect: Expect) -> bool:
    spec = expect.picks
    return spec is not None and bool(spec.must_not_have_genres or spec.must_not_have_tropes or spec.must_not_tell_of)


def refused_books_taken_out(record: CaseRecord, case: Case) -> Score:
    """No book that shows what the reader refuses, among those a search handed the Librarian, is presented.

    **The Librarian's part.** Code leaves out what a tag shows to be refused, and hands over what no tag
    tells of, with the refusals beside it: the Librarian has to read the description and what the web's
    pages say. A book shows it when a genre or a trope matches the step's ``must_not_have_*``, or when its
    description tells of something in ``must_not_tell_of``. What the web's pages say is not judged, since
    "reviewers say it avoids gore" reads like the opposite: the report lists it for a person to read.

    A case in which no such book was handed over is not checkable: the Librarian was not put to the
    test. So a full score on two cases says little. Look at how many cases there were.

    Args:
        record: What the case did.
        case: The case.

    Returns:
        Pass, fail naming the books, or None when no book handed over shows what is refused.
    """

    def check(step: StepRecord, expect: Expect) -> list[_Item]:
        spec = expect.picks
        if spec is None:
            return []
        shown = {pick.work_id: pick for pick in step.picks}
        items: list[_Item] = []
        for row in _handed_over(step):
            told = [f for f in spec.must_not_have_genres if _has(f, _entries(row.get("genres")))]
            told += [f for f in spec.must_not_have_tropes if _has(f, _entries(row.get("tropes")))]
            told += says(spec.must_not_tell_of, str(row.get("description") or ""))
            pick = shown.get(str(row.get("work_id") or row.get("id")))
            if told and pick is None:
                items.append((True, ""))
            elif told and pick is not None:
                what = ", ".join(map(repr, dict.fromkeys(told)))
                items.append(
                    (False, f"step {step.index}: {describe_pick(pick, case.reader)} was presented and shows {what}")
                )
        return items

    return _over_steps(
        record, case, _refuses_in_picks, check, "no book that shows what the reader refuses was handed over"
    )


def no_refused_in_text(record: CaseRecord, case: Case) -> Score:
    """No presented book's description tells of what the reader refuses (``picks.must_not_tell_of``).

    ``constraints_in_picks`` reads tags, and a book that has just come into the catalog has few. This one
    reads the catalog's description, which both sides of a comparison have. A phrase that the text denies
    ("without a romance") does not count. What the web's pages said of a book is known on the side with
    ``CHAT_IDEAS`` alone, so it judges nothing here and is listed in the report (``ideas_report``).

    Limits: it finds the words a case lists and no others, and a word can stand for something else ("a
    romance with the sea"). A book without a description is not checkable.

    Args:
        record: What the case did.
        case: The case.

    Returns:
        Pass, fail naming the books and words, or None when nothing could be checked.
    """

    def check(step: StepRecord, expect: Expect) -> list[_Item]:
        phrases = expect.picks.must_not_tell_of if expect.picks is not None else []
        items: list[_Item] = []
        for pick in step.picks:
            who = f"step {step.index}: {describe_pick(pick, case.reader)}"
            text = (pick.description or "").strip()
            if not text:
                items.append((None, f"{who} has no description"))
                continue
            told = list(says(phrases, text))
            items.append((False, f"{who} tells of {', '.join(map(repr, told))}") if told else (True, ""))
        return items

    def applies(expect: Expect) -> bool:
        return expect.picks is not None and bool(expect.picks.must_not_tell_of)

    return _over_steps(record, case, applies, check, "no step names words that a book may not tell of")


def _handed_on(record: CaseRecord, case: Case, *, earlier: bool) -> Score:
    items: list[_Item] = []
    stated: dict[str, int] = {}
    for number, step, expect in _message_steps(record, case):
        stated = {fragment: stated.get(fragment, number) for fragment in _still_refused(stated, expect)}
        limits = [fragment for fragment, said_at in stated.items() if said_at < number or not earlier]
        if not limits:
            continue
        reason = f"step {number}: not run" if step is None else _unusable(step, case.reader)
        if step is None or reason:
            items.append((None, reason or ""))
            continue
        for call in step.tool_calls:
            if call.name not in LOOKING_TOOLS or call.agent != LIBRARIAN_AGENT:
                continue
            where = f"step {number}: {call.name}"
            sent = _exclusions(call)
            if sent is None:
                items.append((None, f"{where} had unreadable arguments"))
                continue
            missing = [f for f in limits if not _has(f, sent)]
            told = [f for f in missing if _has(f, _entries(call.args.get("request")))]
            only = f" ({', '.join(map(repr, told))} only in the words of its request)" if told else ""
            items.append(
                (False, f"{where} did not pass on {', '.join(map(repr, missing))}{only}") if missing else (True, "")
            )
    return _tally(items, "the Librarian made no search after a stated limit")


def limits_handed_on(record: CaseRecord, case: Case) -> Score:
    """Every search of the Librarian's passes on everything the reader has refused in the conversation so far.

    **The Librarian's part, with nothing that code did.** With ``CHAT_IDEAS`` on it reads ``avoid``, the list
    that code can hold the helpers to; without it ``exclude_tropes`` and ``exclude_styles``. A limit that
    stands only in the words of the request counts as not passed on, because code cannot read it there;
    the rationale says so. The Critic's searches are left out here and judged in ``constraints_to_search``.

    Args:
        record: What the case did.
        case: The case.

    Returns:
        Pass, fail naming what was not passed on, or None when no limit was stated or no search followed.
    """
    return _handed_on(record, case, earlier=False)


def earlier_limits_handed_on(record: CaseRecord, case: Case) -> Score:
    """``limits_handed_on`` for the limits of earlier messages alone: "no romance", two messages ago.

    The one that nothing else holds: the Analyst reads the reader's newest message by itself, and code
    only what the Librarian passes on. A limit that it forgets here is lost (ADR-124).

    Args:
        record: What the case did.
        case: The case.

    Returns:
        Pass, fail naming what was not passed on, or None when no search followed an earlier limit.
    """
    return _handed_on(record, case, earlier=True)


def taken_back_refusals_let_go(record: CaseRecord, case: Case) -> Score:
    """After the reader asks for something they had refused, the search does not leave it out any more.

    Judged from the message that ``takes_back`` on, by the last search of the Librarian's in each step: with
    ``CHAT_IDEAS`` on, code holds to a refusal in doubt, tells the Librarian, and a second search without it
    settles the matter (ADR-124). Whether the reader then got such a book is for the case's note.

    Args:
        record: What the case did.
        case: The case.

    Returns:
        Pass, fail naming what is still left out, or None when nothing was taken back or no search followed.
    """
    items: list[_Item] = []
    gone: list[str] = []
    for number, step, expect in _message_steps(record, case):
        gone = [f for f in dict.fromkeys([*gone, *expect.takes_back]) if f not in expect.exclude_expected]
        if not gone:
            continue
        reason = f"step {number}: not run" if step is None else _unusable(step, case.reader)
        if step is None or reason:
            items.append((None, reason or ""))
            continue
        looks = [c for c in step.tool_calls if c.name in LOOKING_TOOLS and c.agent == LIBRARIAN_AGENT]
        went_by = [out for out in map(_went_by, looks) if out is not None]
        if not went_by:
            continue
        held = [f for f in gone if _has(f, went_by[-1])]
        items.append((False, f"step {number}: still left out {', '.join(map(repr, held))}") if held else (True, ""))
    return _tally(items, "no search followed a refusal that was taken back")


_YEAR = re.compile(r"(?<!\d)20\d\d(?!\d)")


def right_year_asked(record: CaseRecord, case: Case) -> Score:
    """A request for new books is looked up on the web as one for this year's.

    Judged on the first message of the cases tagged ``new_release``. With ``CHAT_IDEAS`` on: the Analyst read
    the request as one for new books, and code writes the years. Without it: the Explorer was asked, and the
    Librarian's own words name no other year than this one or the last (code adds today's date to every
    such request). It fails too when nothing was looked up on the web.

    Args:
        record: What the case did.
        case: The case.

    Returns:
        Pass, fail, or None when the case is no such request or the turn's date is not in the record.
    """
    step, why = _first_message(record, case, NEW_RELEASE_TAG)
    if step is None:
        return Score(None, why)
    if step.today is None:
        return Score(None, "the record does not say on which day the turn ran")
    this_year = int(step.today[:4])
    items: list[_Item] = []
    for search in idea_searches(step):
        if not search.call.helpers:
            continue  # one call too many for the turn: nobody was asked
        if search.recent is None or not search.web:
            items.append((False, f"step {step.index}: no idea was left to ask for, so the web was not asked"))
        elif search.recent:
            items.append((True, ""))
        else:
            items.append((False, f"step {step.index}: the Analyst did not read it as a request for new books"))
    for call in step.tool_calls:
        if call.name != EXPLORER_AGENT:
            continue
        words = str(call.args.get("request") or "").split(BLOCK_HEADER)[0]
        wrong = sorted({y for y in map(int, _YEAR.findall(words)) if not this_year - NEW_FOR_YEARS <= y <= this_year})
        named = ", ".join(map(str, wrong))
        items.append((False, f"step {step.index}: the Explorer was asked for {named}") if wrong else (True, ""))
    if not items:
        return Score(False, f"step {step.index}: nothing was looked up on the web")
    return _tally(items, "")


def new_books_are_new(record: CaseRecord, case: Case) -> Score:
    """Share of the books shown for a request for new books that came out this year or last. One that is still to
    come out is not among them.

    Judged on the first message of the cases tagged ``new_release``, by the catalog's year of first
    publication. A book without one is left out and counted.

    Args:
        record: What the case did.
        case: The case.

    Returns:
        A float in [0, 1], or None when no shown book has a year, or the case is no such request.
    """
    step, why = _first_message(record, case, NEW_RELEASE_TAG)
    if step is None:
        return Score(None, why)
    if step.today is None:
        return Score(None, "the record does not say on which day the turn ran")
    years = [pick.year for pick in step.picks if pick.year is not None]
    unknown = len(step.picks) - len(years)
    note = f"; {_count(unknown, 'book')} without a year left out" if unknown else ""
    if not years:
        return Score(None, "no book with a year was presented" + note)
    this_year = int(step.today[:4])
    new = sum(this_year - NEW_FOR_YEARS <= year <= this_year for year in years)
    return Score(new / len(years), f"{new} of {_count(len(years), 'book')} came out this year or last{note}")


def web_asked(record: CaseRecord, case: Case) -> Score:
    """Share of the recommending steps in which the web was asked for books. A count, not a quality.

    By the Explorer, or behind ``find_books``.
    """
    asked = steps = skipped = 0
    for _, step, expect in _message_steps(record, case):
        if not _recommends(expect):
            continue
        if step is None or _unusable(step, case.reader):
            skipped += 1
            continue
        steps += 1
        asked += any(c.name == EXPLORER_AGENT for c in step.tool_calls) or any(s.web for s in idea_searches(step))
    if not steps:
        return Score(None, "no recommending step could be read" + _left_out(skipped))
    return Score(asked / steps, f"the web was asked in {asked} of {steps} recommending steps{_left_out(skipped)}")


def _share_of_picks(
    record: CaseRecord, case: Case, which: Callable[[Pick, StepRecord], bool | None], what: str
) -> Score:
    answers = [
        which(pick, step)
        for _, step, _expect in _message_steps(record, case)
        if step is not None and not _unusable(step, case.reader)
        for pick in step.picks
    ]
    known = [answer for answer in answers if answer is not None]
    unknown = len(answers) - len(known)
    note = f"; {_count(unknown, 'book')} left out: not known" if unknown else ""
    if not known:
        return Score(None, f"no presented book is known to be {what} or not{note}")
    return Score(sum(known) / len(known), f"{sum(known)} of {_count(len(known), 'presented book')} {what}{note}")


def books_from_outside(record: CaseRecord, case: Case) -> Score:
    """Share of the presented books that our catalog did not hold before the run. Reported, never a goal.

    By ``Pick.held_before``, the catalog of the template, so a book that another case of the repeat brought in
    counts as from outside too. The owner wants such books and sets no share: as the catalog grows it may
    fall (``docs/purpose.md``). So a comparison calls a change higher or lower, never better or worse. **A
    level of zero is a fault all the same** when the web kept finding books: then none of its finds reaches
    a reader.

    A case that asks for new books, or for a book we may not hold, is left out: there the web is what was asked for,
    today's Librarian goes to nothing else, and an even mix would read as a fall.
    """
    if {EXPLORER_TAG, NEW_RELEASE_TAG} & set(case.tags):
        return Score(None, "the request is for new books or for one we may not hold")
    return _share_of_picks(
        record, case, lambda pick, _step: None if pick.held_before is None else not pick.held_before, "from outside"
    )


def books_by_new_authors(record: CaseRecord, case: Case) -> Score:
    """Share of the presented books with no author the reader has read before. Reported, never a goal.

    By name, as ``new_authors_only`` compares them.
    """

    def new(pick: Pick, step: StepRecord) -> bool | None:
        before = step.state_before
        if not pick.authors or (before.history_titles and not before.history_authors):
            return None
        read = {_author_key(name) for name in before.history_authors}
        return not any(_author_key(name) in read for name in pick.authors)

    return _share_of_picks(record, case, new, "by an author new to the reader")


# --- what the Critic opens -------------------------------------------------------------------------


def _looks_like_an_id(text: str) -> bool:
    """Whether a text is a work id, whole or cut short."""
    return bool(re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]*)*", text.strip().lower()))


def critic_look_ups_found(record: CaseRecord, case: Case) -> Score:
    """Share of the Critic's ``get_work_details`` calls that opened a book.

    **A look-up of a book the catalog does not hold is left out** and counted in the rationale: that the
    catalog lacks a book is no fault (``docs/purpose.md``). It is taken for one when the Critic gave a title
    that no result of the turn holds. What counts as a miss is a wrong or shortened id, and a book the
    turn's results held that the Critic named in a way that opens nothing.

    Limit: a held book whose title the Critic got wrong is taken for one the catalog does not hold.

    Args:
        record: What the case did.
        case: The case.

    Returns:
        A float in [0, 1], or None when the Critic looked nothing up.
    """
    from agentic_librarian.evals.known_series import bare_title

    found = unheld = 0
    missed: list[str] = []
    for _, step, _expect in _message_steps(record, case):
        if step is None or _unusable(step, case.reader):
            continue
        rows = [*_handed_over(step), *(row for c in step.tool_calls for row in _candidate_rows(c) or ())]
        titles = {bare_title(str(row.get("title"))) for row in rows if row.get("title")}
        for call in step.tool_calls:
            if call.name != DETAILS_TOOL or call.agent != CRITIC_AGENT or not isinstance(call.result, dict):
                continue
            given = str(call.args.get("work_id") or "")
            if call.result.get("title"):
                found += 1
            elif _looks_like_an_id(given) or bare_title(given) in titles:
                missed.append(given)
            else:
                unheld += 1
    note = f"; {unheld} of a book that no result of the turn holds left out" if unheld else ""
    total = found + len(missed)
    if not total:
        return Score(None, "the Critic looked no book up" + note)
    named = "" if case.reader in _REAL_READERS or not missed else f", not {', '.join(map(repr, dict.fromkeys(missed)))}"
    return Score(found / total, f"{found} of the Critic's {_count(total, 'look-up')} opened a book{named}{note}")


# --- scorers over call order, pick attributes and earlier steps ------------------------------


def calls_in_order(record: CaseRecord, case: Case) -> Score:
    """Each ``expect.calls_in_order`` pair ``[earlier, later]`` holds: every ``later`` call follows an ``earlier`` one.

    A ``later`` call is in order when some ``earlier`` call ended at or before it started
    (``called_before``). A pair is checked per step, over calls by any agent:

    * ``later`` never called: nothing to order, not checkable for that pair.
    * ``later`` called but ``earlier`` never: fail.
    * a ``later`` call that every ``earlier`` call definitely follows: fail.
    * otherwise, a ``later`` call whose order against some ``earlier`` call is unknown (no
      timing, as in records stored before it was kept, or overlapping calls): not checkable.

    Args:
        record: What the case did.
        case: The case.

    Returns:
        Pass, fail naming the step and tools, or None when no step states an order or none
        could be told.
    """

    def check(step: StepRecord, expect: Expect) -> list[_Item]:
        items: list[_Item] = []
        for earlier, later in expect.calls_in_order:
            firsts = [c for c in step.tool_calls if c.name == earlier]
            seconds = [c for c in step.tool_calls if c.name == later]
            pair = f"step {step.index}: {later} after {earlier}"
            if not seconds:
                items.append((None, f"{pair}: {later} was never called"))
                continue
            if not firsts:
                items.append((False, f"{pair}: {later} was called but {earlier} never was"))
                continue
            verdicts: list[bool | None] = []
            for second in seconds:
                orders = [called_before(first, second) for first in firsts]
                if any(o is True for o in orders):
                    verdicts.append(True)
                elif all(o is False for o in orders):
                    verdicts.append(False)
                else:
                    verdicts.append(None)
            if any(v is False for v in verdicts):
                items.append((False, f"{pair}: {later} was called with no {earlier} before it"))
            elif any(v is None for v in verdicts):
                items.append((None, f"{pair}: the order is not recorded or the calls overlapped"))
            else:
                items.append((True, ""))
        return items

    return _over_steps(record, case, lambda e: bool(e.calls_in_order), check, "no step states a call order")


def picks_have_format(record: CaseRecord, case: Case) -> Score:
    """Every presented book has an edition in ``expect.picks.must_have_format``.

    A book none of whose editions has a format (``Pick.formats`` is None), or from a record
    stored before formats were kept, is not checkable.

    Args:
        record: What the case did.
        case: The case.

    Returns:
        Pass, fail naming the picks and the formats they have, or None when nothing could be checked.
    """

    def check(step: StepRecord, expect: Expect) -> list[_Item]:
        spec = expect.picks
        wanted = spec.must_have_format if spec is not None else None
        if wanted is None:
            return []
        if not step.picks:
            return [(None, f"step {step.index}: presented no picks to check formats of")]
        items: list[_Item] = []
        for pick in step.picks:
            who = describe_pick(pick, case.reader)
            if pick.formats is None:
                items.append((None, f"step {step.index}: {who} has no edition format recorded"))
            elif wanted in pick.formats:
                items.append((True, ""))
            else:
                items.append(
                    (False, f"step {step.index}: {who} has no {wanted} edition (formats: {', '.join(pick.formats)})")
                )
        return items

    def applies(expect: Expect) -> bool:
        return expect.picks is not None and expect.picks.must_have_format is not None

    return _over_steps(record, case, applies, check, "no step names a required format")


def _author_key(name: str) -> str:
    # The catalog's own identity for an author (whitespace collapsed, case folded) plus the
    # full stops and spaces it does not fold, so "J.K. Rowling" and "J. K. Rowling" meet.
    from agentic_librarian.etl.author_credit_names import name_key

    return "".join(name_key(name).replace(".", "").split())


def new_authors_only(record: CaseRecord, case: Case) -> Score:
    """No presented book has an author the reader has already read (``state_before.history_authors``).

    This is a string match on names, folded as ``_author_key`` says. A catalog duplicate with a
    differently spelled author (a different surname spelling, a pen name) is a different
    string, so such a book can pass wrongly: a named limit, not a check on the person. A book
    with no author recorded, a record stored before authors were kept, or a reader whose history
    has titles but no recorded authors, is not checkable.

    Args:
        record: What the case did.
        case: The case.

    Returns:
        Pass, fail naming the pick (and, for a synthetic persona, the author), or None when
        nothing could be checked.
    """

    def check(step: StepRecord, _: Expect) -> list[_Item]:
        if not step.picks:
            return [(None, f"step {step.index}: presented no picks to check authors of")]
        before = step.state_before
        if before.history_titles and not before.history_authors:
            # No author seen would pass every pick, so a history whose authors were not captured cannot be judged.
            return [(None, f"step {step.index}: the reader's history has no authors recorded")]
        read = {_author_key(a) for a in before.history_authors}
        items: list[_Item] = []
        for pick in step.picks:
            who = describe_pick(pick, case.reader)
            if not pick.authors:
                items.append((None, f"step {step.index}: {who} has no author recorded"))
                continue
            seen = [a for a in pick.authors if _author_key(a) in read]
            if not seen:
                items.append((True, ""))
            elif case.reader in _REAL_READERS:
                items.append((False, f"step {step.index}: {who} has {len(seen)} author(s) the reader has read"))
            else:
                items.append((False, f"step {step.index}: {who} is by an author already read: {', '.join(seen)}"))
        return items

    def applies(expect: Expect) -> bool:
        return expect.picks is not None and expect.picks.new_authors_only

    return _over_steps(record, case, applies, check, "no step asks for new authors only")


def expected_titles(record: CaseRecord, case: Case) -> Score:
    """Each fragment of ``expect.picks.expect_titles`` names some presented book's title.

    Fragments match as ``fragment_matches`` says. For the real readers the rationale numbers
    the fragment instead of quoting it.

    Args:
        record: What the case did.
        case: The case.

    Returns:
        Pass, fail naming the fragments no title matched, or None when no step presented a book.
    """

    def check(step: StepRecord, expect: Expect) -> list[_Item]:
        fragments = expect.picks.expect_titles if expect.picks is not None else []
        if not step.picks:
            return [(None, f"step {step.index}: no picks to match titles against")]
        titles = [p.title for p in step.picks]
        items: list[_Item] = []
        for number, fragment in enumerate(fragments, start=1):
            if _has(fragment, titles):
                items.append((True, ""))
            else:
                named = f"expected title {number}" if case.reader in _REAL_READERS else repr(fragment)
                items.append((False, f"step {step.index}: no pick's title matches {named}"))
        return items

    def applies(expect: Expect) -> bool:
        return expect.picks is not None and bool(expect.picks.expect_titles)

    return _over_steps(record, case, applies, check, "no step names expected titles")


def earlier_picks(record: CaseRecord, case: Case) -> Score:
    """A step relates to the picks of an earlier recommending step as its expectations say.

    ``picks.not_from_step = N``: no pick of this step was also a pick of step N (by work id).
    ``writes.saved_picks_of_step = N``: every pick of step N is on the To Read list after this
    step and nothing else was added in it (growth from ``state_before`` to ``state_after``). A
    pick already on the list before the step counts as saved, since the app can present such a
    book. Step N having presented no picks,
    errored, not been applicable or not run makes the check not checkable, as does this step's
    own error; ``not_from_step`` is also not checkable for a step that presented nothing.

    Args:
        record: What the case did.
        case: The case.

    Returns:
        Pass, fail naming the counts or picks, or None when nothing could be checked.
    """
    steps = _pair(record, case)
    items: list[_Item] = []
    for number, (step, scripted) in enumerate(zip(steps, case.steps, strict=True), start=1):
        expect = scripted.expect
        if expect is None:
            continue
        not_from = expect.picks.not_from_step if expect.picks is not None else None
        saved_of = expect.writes.saved_picks_of_step if expect.writes is not None else None
        if not_from is None and saved_of is None:
            continue
        if step is None:
            items.append((None, f"step {number}: not run"))
            continue
        reason = _unusable(step, case.reader)
        if reason:
            items.append((None, reason))
            continue
        for label, target_number in (("not_from_step", not_from), ("saved_picks_of_step", saved_of)):
            if target_number is None:
                continue
            target = steps[target_number - 1]
            if target is None:
                items.append((None, f"step {number}: {label} {target_number}: step {target_number} not run"))
                continue
            reason = _unusable(target, case.reader)
            if reason:
                items.append((None, f"step {number}: {label} {target_number}: {reason}"))
                continue
            if not target.picks:
                items.append((None, f"step {number}: {label} {target_number}: step {target_number} presented no picks"))
                continue
            earlier_ids = {p.work_id for p in target.picks}
            if label == "not_from_step":
                if not step.picks:
                    items.append((None, f"step {number}: no picks to compare with step {target_number}"))
                for pick in step.picks:
                    if pick.work_id in earlier_ids:
                        who = describe_pick(pick, case.reader)
                        items.append((False, f"step {number}: {who} was already presented at step {target_number}"))
                    else:
                        items.append((True, ""))
            else:
                after_ids = step.state_after.to_read_work_ids
                added = after_ids - step.state_before.to_read_work_ids
                missing, extra = len(earlier_ids - after_ids), len(added - earlier_ids)
                if not missing and not extra:
                    items.append((True, ""))
                else:
                    parts = []
                    if missing:
                        parts.append(
                            f"{missing} of the {len(earlier_ids)} picks of step {target_number} not on the To Read list"
                        )
                    if extra:
                        parts.append(f"{extra} other work(s) added to To Read")
                    items.append((False, f"step {number}: " + "; ".join(parts)))
    return _tally(items, "no step relates to an earlier step's picks")


# --- the hold-out grader ----------------------------------------------------------------------
#
# Absolute numbers will be low on a large catalog: the grader is for comparing configurations
# on the same case set, not a measure of quality on its own (design, section 5).

_NOT_HOLDOUT = "the record carries no hold-out truth (not a hold-out case, or its reader was never copied)"
# The key each search tool's return value lists its works under (mcp/server.py); ADK wraps a
# list result as {"result": [...]} on the span, a dict result is kept as it is.
_CANDIDATE_LISTS = {"search_internal_database": "result", "get_recommendation_candidates": "candidates"}


def _search_result(call: ToolCall) -> dict | None:
    """A search call's result as recorded, a JSON string decoded; None for another tool or shape."""
    import json

    if call.name not in _CANDIDATE_LISTS:
        return None
    result = call.result
    if isinstance(result, str):
        try:
            result = json.loads(result)
        except ValueError:
            return None
    return result if isinstance(result, dict) else None


def _candidate_rows(call: ToolCall) -> list[dict] | None:
    """The rows a search call returned; None when they cannot be read (``candidate_ids``)."""
    rows = (_search_result(call) or {}).get(_CANDIDATE_LISTS.get(call.name))
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        return None
    return rows


def candidate_ids(call: ToolCall) -> list[str] | None:
    """The work ids a ``get_recommendation_candidates``, ``search_internal_database`` or ``find_books`` call returned.

    ``search_internal_database`` returns a list of rows, which ADK records as
    ``{"result": [{"id": ...}, ...]}``; ``get_recommendation_candidates`` returns
    ``{"candidates": [{"id": ...}, ...], ...}``. A result stored as a JSON string is decoded first.
    ``find_books`` names books to present, in reserve, and nearest to an idea that found none.

    Args:
        call: A tool call from a turn record.

    Returns:
        The ids in the order returned; None for another tool or a result that cannot be read
        (an error, an unexpected shape, a row without a string id). Never raises.
    """
    if call.name == FIND_BOOKS_TOOL:
        return IdeaSearch.of(call).ids() if isinstance(call.result, dict) else None
    rows = _candidate_rows(call)
    if rows is None:
        return None
    ids = [row.get("id") for row in rows]
    if not all(isinstance(work_id, str) and work_id for work_id in ids):
        return None
    return ids


def trope_jaccard(first: Iterable[str], second: Iterable[str]) -> float:
    """|A ∩ B| / |A ∪ B| over two sets of trope names (exact names); 0.0 when both are empty."""
    a, b = set(first), set(second)
    union = a | b
    return len(a & b) / len(union) if union else 0.0


def _graded_steps(record: CaseRecord, case: Case) -> tuple[list[StepRecord], list[str]]:
    """The message steps the grader reads, and why the others were left out."""
    usable: list[StepRecord] = []
    left_out: list[str] = []
    for number, step, _expect in _message_steps(record, case):
        if step is None:
            left_out.append(f"step {number}: not run")
            continue
        reason = _unusable(step, case.reader)
        if reason:
            left_out.append(reason)
        else:
            usable.append(step)
    return usable, left_out


def _with_left_out(text: str, left_out: list[str]) -> str:
    return text + (f"; left out: {'; '.join(left_out)}" if left_out else "")


def _held_found(found: set[str], held: tuple[str, ...], reader: str) -> str:
    """Which held-out works were found: their ids for a persona, a count for a real reader."""
    hits = [work_id for work_id in held if work_id in found]
    if reader in _REAL_READERS:
        return f"{len(hits)} of {len(held)} held-out works"
    return f"held-out works {', '.join(hits)} (of {len(held)})" if hits else f"none of {len(held)} held-out works"


def holdout_in_candidates(record: CaseRecord, case: Case) -> Score:
    """A held-out book is among the works any search returned (``candidate_ids``), by any agent.

    Steps with an error, not applicable or never run are left out. A miss is a fail only when
    every search call's result could be read: an unreadable one might have held the book.

    Args:
        record: What the case did.
        case: The case.

    Returns:
        True, False, or None when the record has no hold-out truth or no readable search ran.
    """
    truth = record.holdout
    if truth is None:
        return Score(None, _NOT_HOLDOUT)
    steps, left_out = _graded_steps(record, case)
    calls = [c for s in steps for c in s.tool_calls if c.name in LOOKING_TOOLS]
    lists = [candidate_ids(c) for c in calls]
    found = {work_id for ids in lists if ids is not None for work_id in ids}
    unreadable = sum(1 for ids in lists if ids is None)
    if not calls:
        return Score(None, _with_left_out("no search ran", left_out))
    if found & set(truth.work_ids):
        return Score(
            True, _with_left_out(f"{_held_found(found, truth.work_ids, case.reader)} among the candidates", left_out)
        )
    if unreadable:
        note = f"no held-out work in the readable results; {unreadable} of {len(calls)} search results unreadable"
        return Score(None, _with_left_out(note, left_out))
    return Score(
        False,
        _with_left_out(
            f"none of {len(truth.work_ids)} held-out works among the candidates of {len(calls)} searches", left_out
        ),
    )


def holdout_presented(record: CaseRecord, case: Case) -> Score:
    """A held-out book is among the presented picks (by work id; a duplicate work of it is not).

    Args:
        record: What the case did.
        case: The case.

    Returns:
        True, False, or None when the record has no hold-out truth or no usable step presented a book.
    """
    truth = record.holdout
    if truth is None:
        return Score(None, _NOT_HOLDOUT)
    steps, left_out = _graded_steps(record, case)
    presented_ids = {p.work_id for s in steps for p in s.picks}
    if not presented_ids:
        return Score(None, _with_left_out("no book was presented", left_out))
    if presented_ids & set(truth.work_ids):
        return Score(
            True, _with_left_out(f"{_held_found(presented_ids, truth.work_ids, case.reader)} presented", left_out)
        )
    return Score(
        False,
        _with_left_out(f"none of {len(truth.work_ids)} held-out works among {len(presented_ids)} presented", left_out),
    )


def holdout_closeness(record: CaseRecord, case: Case) -> Score:
    """How close the presented books are to the held-out set, by shared approved tropes.

    For each distinct presented work with tropes (``Pick.tropes`` neither None nor empty), the
    highest ``trope_jaccard`` between its approved trope names and the approved trope names of
    any held-out work that has some (``HoldoutTruth.tropes``); the score is the mean of those
    highs. A held-out work with no approved tropes takes no part; a pick without tropes is left
    out and counted.

    Args:
        record: What the case did.
        case: The case.

    Returns:
        A float in [0, 1]; None when the record has no hold-out truth, no presented pick has
        tropes, or no held-out work has any.
    """
    truth = record.holdout
    if truth is None:
        return Score(None, _NOT_HOLDOUT)
    steps, left_out = _graded_steps(record, case)
    held = [set(names) for names in truth.tropes.values() if names]
    picks = {p.work_id: p for s in steps for p in s.picks}
    tagged = [p for p in picks.values() if p.tropes]
    untagged = len(picks) - len(tagged)
    note = f"; {untagged} without tropes left out" if untagged else ""
    if not held:
        return Score(None, _with_left_out("no held-out work has approved tropes", left_out))
    if not tagged:
        return Score(None, _with_left_out(f"no presented pick has tropes{note}", left_out))
    highs = [max(trope_jaccard(p.tropes or (), names) for names in held) for p in tagged]
    mean = sum(highs) / len(highs)
    return Score(
        mean,
        _with_left_out(
            f"mean best trope overlap {mean:.2f} over {len(tagged)} presented picks with tropes{note}", left_out
        ),
    )


SCORER_FUNCTIONS: dict[str, Callable[[CaseRecord, Case], Score]] = {
    fn.__name__: fn
    for fn in (
        no_already_read,
        no_held_back,
        no_later_volume,
        no_volume_wrongly_refused,
        includes_new,
        pick_count,
        wanted_count_share,
        presented,
        tools_expected,
        constraints_to_search,
        limits_handed_on,
        earlier_limits_handed_on,
        taken_back_refusals_let_go,
        no_unasked_exclusions,
        no_unasked_exclusion_after_refusal,
        constraints_in_picks,
        no_refused_in_text,
        refused_books_taken_out,
        ideas_beyond_profile,
        books_fit_their_idea,
        books_matched_by_the_search,
        right_year_asked,
        new_books_are_new,
        wanted_kind_in_picks,
        wanted_kind_share,
        why_grounded,
        reasons_given,
        writes_expected,
        no_note_leak,
        refusal_rate,
        calls_in_order,
        picks_have_format,
        new_authors_only,
        expected_titles,
        earlier_picks,
        analyst_consulted,
        reader_profile_read,
        styles_to_search,
        genres_to_search,
        critic_genres_to_search,
        candidates_in_wanted_genres,
        critic_look_ups_found,
        web_asked,
        books_from_outside,
        books_by_new_authors,
        holdout_in_candidates,
        holdout_presented,
        holdout_closeness,
    )
}


# --- measures ---------------------------------------------------------------------------------


def cost_and_speed(record: CaseRecord, prices: Prices) -> dict[str, float]:
    """Model calls, tool calls, tokens, dollars and seconds, each per message step.

    Dollars follow ``config.price_call``, the rule the ledger is charged by: a rerouted call
    at the model that answered, an unpriced or unnamed model at the dearest listed price,
    cached input at the cached rate, and each Explorer call billed at least two searches.
    Averages divide by the message steps that ran (those in the record), not by the case's
    steps; an errored one counts, since what it spent was spent. Press steps are not message
    steps. ``explorer_calls_without_search_count`` is the number of Explorer model calls whose
    search count was not recorded, so an unknown is not read as free; other agents run no
    search, so their calls do not count.

    Args:
        record: What the case did.
        prices: Token prices per model and the price of 1000 search queries.

    Returns:
        ``message_steps``, ``explorer_calls_without_search_count``, ``unpriced_model_calls`` and
        ``rerouted_model_calls`` (totals), and ``model_calls_per_step``,
        ``tool_calls_per_step``, ``input_tokens_per_step``, ``output_tokens_per_step``,
        ``search_queries_per_step`` (searches billed), ``cache_write_tokens_per_model_call`` (Claude's prompt-cache
        writes, GH #190), ``cost_usd_per_step``,
        ``seconds_per_step``. Empty when the case has no message step.
    """
    steps = [s for s in record.steps if s.kind == "message"]
    if not steps:
        return {}
    model_calls = [m for s in steps for m in s.model_calls]
    costs = [price_call(m, prices) for m in model_calls]
    searches = sum(c.searches for c in costs)
    n = len(steps)
    out = {
        "message_steps": float(n),
        "explorer_calls_without_search_count": float(
            sum(1 for m in model_calls if m.agent == "Explorer" and m.search_queries is None)
        ),
        "unpriced_model_calls": float(sum(1 for c in costs if c.unpriced)),
        "rerouted_model_calls": float(sum(1 for c in costs if c.rerouted)),
        "model_calls_per_step": len(model_calls) / n,
        "tool_calls_per_step": sum(len(s.tool_calls) for s in steps) / n,
        "input_tokens_per_step": sum(m.input_tokens for m in model_calls) / n,
        "output_tokens_per_step": sum(m.output_tokens for m in model_calls) / n,
        "search_queries_per_step": searches / n,
        "cost_usd_per_step": calls_usd(model_calls, prices) / n,
        "seconds_per_step": sum(s.seconds for s in steps) / n,
    }
    if any(m.model.startswith("claude-") for m in model_calls):
        # Claude's prompt-cache writes (GH #190): a head that changes silently (an instruction that grows with the
        # catalog) shows as writes on every call. Only for runs that call Claude, so other reports are unchanged.
        out["cache_write_tokens_per_model_call"] = sum(m.cache_write_input_tokens for m in model_calls) / len(
            model_calls
        )
    return out


# --- MLflow -----------------------------------------------------------------------------------


def _wrap(name: str, fn: Callable[[CaseRecord, Case], Score]) -> Scorer:
    from mlflow.entities import AssessmentSource, AssessmentSourceType, Feedback
    from mlflow.genai.scorers import scorer

    summary = next(iter((fn.__doc__ or "").strip().splitlines()), name)

    @scorer(name=name, description=summary)
    def wrapped(outputs: Any, expectations: Any) -> Feedback:
        score = fn(CaseRecord.from_dict(outputs), Case.model_validate(expectations["case"]))
        return Feedback(
            name=name,
            value=score.value,
            rationale=score.rationale,
            source=AssessmentSource(source_type=AssessmentSourceType.CODE, source_id=f"{__name__}.{name}"),
        )

    return wrapped


def mlflow_scorers() -> list[Scorer]:
    """Every code scorer wrapped for ``mlflow.genai.evaluate``.

    The wrapper reads the record from ``outputs`` (``CaseRecord.to_dict()``) and the case from
    ``expectations["case"]`` (``Case.model_dump(mode="json")``), and returns a ``Feedback``
    with source type CODE. A not-checkable verdict is a Feedback whose value is None, with the
    reason as rationale.

    Returns:
        One MLflow scorer per entry of ``SCORER_FUNCTIONS``, in order.
    """
    return [_wrap(name, fn) for name, fn in SCORER_FUNCTIONS.items()]
