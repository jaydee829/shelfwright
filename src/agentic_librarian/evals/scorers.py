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

import json
import re
from collections.abc import Callable, Collection, Iterable, Iterator
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any
from uuid import UUID

from agentic_librarian.chat.brief import BLOCK_FOOTER, BLOCK_HEADER
from agentic_librarian.chat.thread_note import NOTE_HEADER
from agentic_librarian.etl.genre_match import asked_genres
from agentic_librarian.evals.cases import Case, Expect, PickExpect, WriteExpect
from agentic_librarian.evals.config import Prices, calls_usd, price_call
from agentic_librarian.evals.constants import REAL_READERS
from agentic_librarian.evals.errors import EvalInputError
from agentic_librarian.evals.records import (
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
LOOK_UP_TOOL = "enrich_and_persist_work"
# Both search tools' own default for ``limit`` (mcp/server.py; a test ties them).
SEARCH_LIMIT = 10
READER_PROFILE_TOOL = "get_reader_profile"
DEFAULT_PICK_COUNT = 3
REREAD_TAG = "[Re-read"
APP_NOTE_MARKER = "APP NOTE"
# The app note alone: what ``review`` cuts from the conversation it shows. A leaked block of the
# brief stays in it, so that the owner sees what the reader saw.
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
    another work of that title is in the history: a discovery can create a duplicate work.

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
            or (_normalize(p.title) in read_titles and p.work_id not in before.reread_eligible_work_ids)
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


def pick_count(record: CaseRecord, case: Case) -> Score:
    """The number presented matches the request: ``expect.picks.count``, else 3.

    Args:
        record: What the case did.
        case: The case.

    Returns:
        Pass, fail naming the counts, or None when the case has no ``recommend`` step.
    """

    def check(step: StepRecord, expect: Expect) -> list[_Item]:
        wanted = DEFAULT_PICK_COUNT
        if expect.picks is not None and expect.picks.count is not None:
            wanted = expect.picks.count
        if len(step.picks) == wanted:
            return [(True, "")]
        return [(False, f"step {step.index}: presented {len(step.picks)} picks, wanted {wanted}")]

    return _over_steps(record, case, _recommends, check, "no recommend step")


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


def of_wanted_kind(genres: Collection[str], wanted: Iterable[str], unwanted: Iterable[str]) -> bool | None:
    """Whether a book with these genres is the kind a step wants; None when it has no genre recorded.

    It carries a genre ``must_have_genres`` names and none ``must_not_have_genres`` does. A
    fantasy novel the catalog also files under History is not the history book wanted by a reader
    who rated fantasy low.

    Args:
        genres: The book's genres.
        wanted: The step's ``must_have_genres`` fragments.
        unwanted: The step's ``must_not_have_genres`` fragments.

    Returns:
        True or False, or None without genres.
    """
    if not genres:
        return None
    return any(_has(f, genres) for f in wanted) and not any(_has(f, genres) for f in unwanted)


def _kinds(step: StepRecord, expect: PickExpect) -> list[bool | None]:
    return [of_wanted_kind(p.genres, expect.must_have_genres, expect.must_not_have_genres) for p in step.picks]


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
        checked: no step states a kind, none presented a book, or picks with no genres recorded
        could turn the verdict.
    """

    def check(step: StepRecord, expect: Expect) -> list[_Item]:
        if expect.picks is None or not step.picks:
            return [(None, f"step {step.index}: no picks to judge")]
        kinds = _kinds(step, expect.picks)
        total, wanted, unknown = len(kinds), kinds.count(True), kinds.count(None)
        if 2 * wanted > total:
            return [(True, "")]
        if 2 * (wanted + unknown) > total:
            verb = "has" if unknown == 1 else "have"
            return [(None, f"step {step.index}: {unknown} of {total} picks {verb} no genres recorded")]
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
    that state a kind. A pick with no genres recorded is left out and counted in the rationale, as
    are steps with an error, not applicable or never run.

    Args:
        record: What the case did.
        case: The case.

    Returns:
        A float in [0, 1], or None when no step states a kind or no pick with genres was presented.
    """
    asked = wanted = known = unknown = skipped = 0
    for _, step, expect in _message_steps(record, case):
        if not _wants_a_kind(expect) or expect.picks is None:
            continue
        asked += 1
        if step is None or _unusable(step, case.reader):
            skipped += 1
            continue
        kinds = _kinds(step, expect.picks)
        wanted += kinds.count(True)
        unknown += kinds.count(None)
        known += len(kinds) - kinds.count(None)
    if not asked:
        return Score(None, "no step names a wanted kind")
    note = (f"; {_count(unknown, 'pick')} with no genres left out" if unknown else "") + _left_out(skipped)
    if not known:
        return Score(None, "no pick with genres was presented" + note)
    return Score(wanted / known, f"{wanted} of {_count(known, 'pick')} are of the wanted kind{note}")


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
    are left out.

    Args:
        record: What the case did.
        case: The case.

    Returns:
        A float in [0, 1], or None when no presented pick's call could be read.
    """
    from agentic_librarian.pitches.service import supplies_because

    given = judged = unread = skipped = 0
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
            judged += 1
            given += any(supplies_because(item.get("because_tropes"), item.get("because_title")) for item in calls)
    notes = [f"{unread} picks whose call was not in the trace left out"] if unread else []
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
    """Every exclusion a search call carried, or None when its arguments could not be read."""
    if "_raw" in call.args:
        return None
    found: list[str] = []
    for name in EXCLUSION_ARGUMENTS:
        value = call.args.get(name)
        if isinstance(value, str):
            found.append(value)
        elif isinstance(value, (list, tuple)):
            found.extend(str(v) for v in value)
    return found


def _searches_ran(step: StepRecord) -> list[tuple[str, str, list[str] | None]]:
    """Each catalog search of a step as it ran: agent, tool, and exclusions (None: not known).

    The Critic's come from the turn's brief when it kept one (``StepRecord.searches``), because
    code adds exclusions inside the tool and the trace holds what the model typed. Every other
    search runs as typed.
    """
    calls = [c for c in step.tool_calls if c.name in SEARCH_TOOLS]
    if step.searches is None:
        return [(c.agent, c.name, _exclusions(c)) for c in calls]
    ran = [(c.agent, c.name, _exclusions(c)) for c in calls if c.agent != CRITIC_AGENT]
    noted = [s for s in step.searches if s.agent == CRITIC_AGENT]
    ran += [(s.agent, s.tool, [*s.exclude_tropes, *s.exclude_styles]) for s in noted]
    return ran + [(CRITIC_AGENT, "search", None)] * _not_noted(step)


def _not_noted(step: StepRecord) -> int:
    """How many of the Critic's searches ran without the turn's brief noting them. A call that came
    back as an error result is not one: ADK answers so when an argument is missing, without running
    the tool."""
    ran = [
        c
        for c in step.tool_calls
        if c.agent == CRITIC_AGENT and c.name in SEARCH_TOOLS and not _is_error_result(c.result)
    ]
    return max(0, len(ran) - sum(s.agent == CRITIC_AGENT for s in step.searches or ()))


def constraints_to_search(record: CaseRecord, case: Case) -> Score:
    """After a stated constraint, every search carries exclusions covering it.

    A step's ``exclude_expected`` holds for that step and every later one. Each fragment must
    match (``fragment_matches``) at least one entry in the ``exclude_tropes`` or
    ``exclude_styles`` of every ``get_recommendation_candidates`` and
    ``search_internal_database`` call, whichever agent made it, so a sub-agent's own search
    without exclusions fails.

    With ``CHAT_AGENT_BRIEF`` on, the Critic's searches are judged as they ran, with what code
    added (``_searches_ran``): that is what the reader gets. So a gain on the Critic's part says
    that the wiring works, not that the Critic did better. The rationale counts the searches that
    only code made right, and ``critic_exclusions_asked`` reads what the Critic typed itself. The
    Librarian's own searches gain nothing and are judged as typed on both sides.

    Args:
        record: What the case did.
        case: The case.

    Returns:
        Pass, fail naming the step, agent, tool and missing fragments, or None when no constraint
        was stated or no search followed one.
    """
    fragments: list[str] = []
    items: list[_Item] = []
    added = 0

    def covered(exclusions: list[str] | None) -> bool:
        return exclusions is not None and all(_has(f, exclusions) for f in fragments)

    for number, (step, scripted) in enumerate(zip(_pair(record, case), case.steps, strict=True), start=1):
        expect = scripted.expect
        if expect is not None:
            fragments.extend(f for f in expect.exclude_expected if f not in fragments)
        if not fragments or scripted.say is None:
            continue
        if step is None:
            items.append((None, f"step {number}: not run"))
            continue
        reason = _unusable(step, case.reader)
        if reason:
            items.append((None, reason))
            continue
        ran = _searches_ran(step)
        for agent, tool, exclusions in ran:
            where = f"step {step.index}: {agent} {tool}"
            if exclusions is None:
                items.append((None, f"{where} had unreadable arguments"))
                continue
            missing = [f for f in fragments if not _has(f, exclusions)]
            if missing:
                items.append((False, f"{where} lacks exclusions covering {', '.join(map(repr, missing))}"))
            else:
                items.append((True, ""))
        typed = [_exclusions(c) for c in step.tool_calls if c.agent == CRITIC_AGENT and c.name in SEARCH_TOOLS]
        kept = sum(covered(exclusions) for agent, _tool, exclusions in ran if agent == CRITIC_AGENT)
        added += max(0, kept - sum(map(covered, typed)))
    score = _tally(items, "no search followed a stated constraint")
    if not added:
        return score
    note = f"; {added} of the Critic's searches kept to it only because code added it"
    return replace(score, rationale=score.rationale + note)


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

    This reads "the reader stated nothing to avoid" from the case file: a case whose reader
    does say what to avoid must state it in ``exclude_expected``, or the exclusion is judged
    here as unasked.

    Limits: it reads only the arguments of the two search tools. It does not see a constraint
    the Librarian handed the Critic in words, or one an agent applied by leaving books out.
    And an agent may send an exclusion for a reason this scorer cannot tell from a fault (a
    book the reader dismissed a turn earlier, say), so its pass rate on the cases written
    before it is not meaningful on its own: what counts is the paired difference between two
    configurations on the same cases.

    With ``CHAT_AGENT_BRIEF`` on, code passes the Librarian's exclusions on to the Critic's
    searches. Those are not read here and need not be: one the reader never asked for has already
    failed the step on the Librarian's own search.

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
        for call in (c for c in step.tool_calls if c.name in SEARCH_TOOLS):
            where = f"step {step.index}: {call.agent} {call.name}"
            exclusions = _exclusions(call)
            if exclusions is None:
                items.append((None, f"{where} had unreadable arguments"))
                continue
            sent = [entry for entry in exclusions if entry.strip()]
            if not sent:
                items.append((True, ""))
                continue
            named = "" if case.reader in _REAL_READERS else f" ({', '.join(map(repr, sent))})"
            items.append(
                (False, f"{where} carried {_count(len(sent), 'exclusion')}{named} the reader had not asked for")
            )
    return _tally(items, "no search ran before a stated constraint")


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

    That is the app note, whole or by its name, and the block of facts a helper is handed with
    ``CHAT_AGENT_BRIEF`` on: its header, its last line, the line of what to avoid, and any line
    that carries a work id.

    Limit: it looks for the text as written. A reply that retells the block in other words
    passes.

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

    Steps with an error, not applicable, or never run are left out and counted in the rationale.

    Args:
        record: What the case did.
        case: The case.

    Returns:
        A float in [0, 1], or None when there were no attempts.
    """
    picks = refusals = skipped = 0
    for _, step, _expect in _message_steps(record, case):
        if step is None or _unusable(step, case.reader):
            skipped += 1
            continue
        picks += len(step.picks)
        refusals += len(step.refusals)
    note = f"; {skipped} step with an error, not applicable or not run left out" if skipped else ""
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


def analyst_consulted(record: CaseRecord, case: Case) -> Score:
    """Share of the recommending steps in which the Librarian received an answer from the Analyst.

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
        if any(_analyst_answered(c) for c in step.tool_calls):
            answered += 1
        elif any(c.name == ANALYST_AGENT for c in step.tool_calls):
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
    counts that.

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


# --- the brief: is it handed over, and does the Critic work from it (GH #182) -------------------
# With CHAT_AGENT_BRIEF on, code adds facts to what the helpers are asked and exclusions to the
# Critic's searches (ADR-116). ``brief_applied`` says that code did its part, and nothing about a
# model. The ``critic_*`` measures read only what the Critic itself typed or answered, alike on both
# sides of a comparison. evals/cases/README.md ("The brief's cases and
# measures") and ADR-117 repeat the limits.


def _words(text: object) -> str:
    """A text as its words alone. The block changes quotes, bars, brackets and semicolons
    (``thread_note.clean_field``) and a model the case, so a copy must match without them."""
    return " ".join(re.findall(r"[^\W_]+", str(text).casefold()))


def _entries(value: Any) -> list[str]:
    """The texts of a model-supplied list, without blank ones. A text alone is a list of one."""
    values = [value] if isinstance(value, str) else value if isinstance(value, (list, tuple)) else ()
    return [entry for entry in values if isinstance(entry, str) and _words(entry)]


def _count_searches(number: int) -> str:
    return f"{number} search{'' if number == 1 else 'es'}"


@dataclass(frozen=True)
class _CriticRun:
    """One time the Librarian handed work to the Critic.

    Attributes:
        call: The hand-over; its result is the Critic's answer.
        targets: The Analyst's latest answer that had reached the Librarian by then; None without one.
        searches: The catalog searches the Critic made in it.
    """

    call: ToolCall
    targets: dict | None
    searches: tuple[ToolCall, ...]


def _critic_runs(step: StepRecord) -> list[_CriticRun]:
    """The Critic's runs of one step.

    A step's calls are in start order (``records.calls_from_trace``), so a call of the Critic's
    belongs to the hand-over before it. Two hand-overs at once cannot be told apart: the later one
    gets both runs' searches.
    """

    def reached(answer: ToolCall, handed: ToolCall) -> bool:
        # An answer still under way when the Critic was called was not there to be handed over.
        # Records without timing go by the order alone.
        return called_before(answer, handed) is True or None in (answer.ended_ns, handed.started_ns)

    calls = step.tool_calls
    starts = [n for n, c in enumerate(calls) if c.name == CRITIC_AGENT]
    runs = []
    for start in starts:
        end = next((later for later in starts if later > start), len(calls))
        answers = [c.result for c in calls[:start] if _analyst_answered(c) and reached(c, calls[start])]
        own = tuple(c for c in calls[start:end] if c.agent == CRITIC_AGENT and c.name in SEARCH_TOOLS)
        runs.append(_CriticRun(calls[start], answers[-1] if answers else None, own))
    return runs


def _runs_with_targets(record: CaseRecord, case: Case) -> tuple[list[tuple[_CriticRun, dict]], str]:
    """The Critic's runs of the usable steps for which the Analyst had answered, each with that
    answer, and a note of what was left out."""
    steps, left_out = _graded_steps(record, case)
    runs = [run for step in steps for run in _critic_runs(step)]
    judged = [(run, run.targets) for run in runs if run.targets is not None]
    without = len(runs) - len(judged)
    note = f"; {_count(without, 'run')} without the Analyst's targets left out" if without else ""
    return judged, note + _left_out(len(left_out))


def critic_own_targets(record: CaseRecord, case: Case) -> Score:
    """Share of the Critic's runs that searched the catalog with targets of the Critic's own.

    A run counts when, in one of its searches, less than half of the ``target_tropes`` are tropes,
    styles or genres of the Analyst's latest answer. Lower is better: the Critic is asked to rank by
    the reader's targets. **This is the measure that decides on the brief** (GH #182): code hands the
    Analyst's targets over, and only the Critic can use them. Nothing in it is code's doing: what
    code adds to the Critic's searches is exclusions, never a target. A run without a search counts
    as 0, since a Critic that ranks what it was given has no targets of its own; the rationale says
    how many searched. A run before which the Analyst had not answered is left out.

    Limits: it falls both when the Critic searches with the Analyst's targets and when it no longer
    searches (``critic_targets_named`` covers the runs without a search). A target in other words
    ("twisty plots" for "Plot Twist") counts as the Critic's own. And it says nothing about whether
    the ranking was better.

    Args:
        record: What the case did.
        case: The case.

    Returns:
        A float in [0, 1], or None when no run of the Critic's could be judged.
    """
    runs, note = _runs_with_targets(record, case)
    if not runs:
        return Score(None, "no run of the Critic's could be judged" + note)
    own = searched = unreadable = 0
    strange: list[str] = []
    for run, targets in runs:
        given = {_words(text) for kind in ("tropes", "styles", "genres") for text in _entries(targets.get(kind))}
        asked = [_entries(call.args.get("target_tropes")) for call in run.searches]
        off = [texts for texts in asked if 2 * sum(_words(text) in given for text in texts) < len(texts)]
        unreadable += sum("_raw" in call.args for call in run.searches)
        searched += bool(run.searches)
        own += bool(off)
        strange += [text for texts in off for text in texts if _words(text) not in given]
    # What an agent looks for on a reader's behalf says what that reader likes.
    named = "" if case.reader in _REAL_READERS or not strange else f" ({', '.join(dict.fromkeys(strange))})"
    if unreadable:
        note = f"; {_count_searches(unreadable)} with unreadable arguments left out" + note
    return Score(
        own / len(runs),
        f"the Critic searched with targets of its own{named} in {own} of {_count(len(runs), 'run')}"
        f" (it searched in {searched}){note}",
    )


def critic_targets_named(record: CaseRecord, case: Case) -> Score:
    """Share of the Critic's answers that name at least one trope of the Analyst's.

    A count of what happened (GH #182): whether the ranking is argued from the targets, also in the
    runs in which the Critic made no search. The trope's words must stand in the answer in their
    order; case and punctuation do not matter. Styles are not looked for: "dark" or "dry" stands in
    many an answer about a book. Runs before which the Analyst had not answered, and runs whose
    answer did not reach the Librarian, are left out.

    Limits: naming a trope is not ranking by it, and a Critic that repeats its block back would
    score full marks. An answer can also name one because a book it opened has it. A long name
    ("AI Consciousness / Pinocchio Syndrome") is seldom written out, so the level is low by itself:
    read the difference.

    Args:
        record: What the case did.
        case: The case.

    Returns:
        A float in [0, 1], or None when no answer of the Critic's could be judged.
    """
    runs, note = _runs_with_targets(record, case)
    named = judged = unanswered = 0
    for run, targets in runs:
        tropes = [_words(text) for text in _entries(targets.get("tropes"))]
        result = run.call.result
        if not tropes:
            continue
        if result is None or _is_error_result(result):
            unanswered += 1
            continue
        answer = _words(result if isinstance(result, str) else json.dumps(result, ensure_ascii=False))
        judged += 1
        named += any(f" {trope} " in f" {answer} " for trope in tropes)
    if unanswered:
        note = f"; {_count(unanswered, 'run')} without an answer left out" + note
    if not judged:
        return Score(None, "no answer of the Critic's could be judged" + note)
    return Score(named / judged, f"{named} of {_count(judged, 'answer')} of the Critic's named a target trope{note}")


def critic_exclusions_asked(record: CaseRecord, case: Case) -> Score:
    """Of what the Librarian's searches had left out by then, the share the Critic's own searches asked to leave out.

    A count of what happened (GH #182), read from what the Critic typed. With the brief on, code
    adds whatever is missing, so what the search ran with is complete by construction and is not
    counted here (``brief_applied`` checks it, ``constraints_to_search`` judges by it). Pooled over
    the Critic's searches that followed an exclusion of the Librarian's, and over both kinds of
    exclusion: a trope the Critic leaves out as a style counts as asked.

    Limits: only the same words count, so "nothing scary" for "Horror" counts as missing. A low
    share with the brief on costs the reader nothing, since code fills it in. In few cases does the
    reader state something to avoid and the Critic search, so the row can be under five paired
    cases.

    Args:
        record: What the case did.
        case: The case.

    Returns:
        A float in [0, 1], or None when no search of the Critic's had anything to repeat.
    """
    steps, left_out = _graded_steps(record, case)
    wanted = asked = searches = 0
    for step in steps:
        before: set[str] = set()
        for call in (c for c in step.tool_calls if c.name in SEARCH_TOOLS):
            typed = {_words(text) for name in EXCLUSION_ARGUMENTS for text in _entries(call.args.get(name))}
            if call.agent == LIBRARIAN_AGENT:
                before |= typed
            elif call.agent == CRITIC_AGENT and before and "_raw" not in call.args:
                searches += 1
                wanted += len(before)
                asked += len(before & typed)
    note = _left_out(len(left_out))
    if not wanted:
        return Score(None, "no search of the Critic's followed an exclusion of the Librarian's" + note)
    return Score(
        asked / wanted,
        f"the Critic itself asked for {asked} of {_count(wanted, 'exclusion')} of the Librarian's, over"
        f" {_count_searches(searches)}{note}",
    )


# A work id, or the beginning of one: a model sometimes cuts it short.
_ID_LIKE = re.compile(r"[0-9a-f]{8}(-[0-9a-f]*)*", re.IGNORECASE)


def _held_titles(step: StepRecord) -> set[str]:
    """The titles, as words, of the books the turn's catalog results held: those its searches
    returned and those a look-up stored."""
    titles = set()
    for call in step.tool_calls:
        titles |= {_words(row.get("title") or "") for row in _candidate_rows(call) or ()}
        if call.name == LOOK_UP_TOOL:
            stored = call.result.get("result") if isinstance(call.result, dict) else call.result
            if _is_work_id(stored):
                titles.add(_words(call.args.get("title") or ""))
    return titles - {""}


def _look_ups(record: CaseRecord, case: Case) -> tuple[list[tuple[ToolCall, bool]], str]:
    """The Critic's look-ups of a book's details, each with whether it opened one, and a note of
    what was left out.

    A look-up that opened nothing is left out when it gave neither an id nor the title of a book the
    turn's catalog results held. There was no such book to open, and a suggestion from outside the
    catalog is not a fault (docs/purpose.md).
    """
    steps, left_out = _graded_steps(record, case)
    read: list[tuple[ToolCall, bool]] = []
    unreadable = unheld = 0
    for step in steps:
        held = _held_titles(step)
        for call in step.tool_calls:
            if call.agent != CRITIC_AGENT or call.name != DETAILS_TOOL:
                continue
            result, given = _decoded(call.result), str(call.args.get("work_id"))
            if result is None:
                unreadable += 1
            # A book's details always carry its title; a look-up that opened none returns {} or an error.
            elif "title" in result:
                read.append((call, True))
            elif _ID_LIKE.fullmatch(given) or any(f" {title} " in f" {_words(given)} " for title in held):
                read.append((call, False))
            else:
                unheld += 1
    note = f"; {_count(unreadable, 'look-up')} with an unreadable result left out" if unreadable else ""
    if unheld:
        note += f"; {unheld} of a book the turn's catalog results do not hold left out"
    return read, note + _left_out(len(left_out))


def critic_look_ups_found(record: CaseRecord, case: Case) -> Score:
    """Share of the Critic's ``get_work_details`` calls that opened a book.

    The owner's mark for the brief is a level, at least 95%, not a gain (GH #182): since a title
    opens a book found in the turn (PR #345), nearly all look-ups work without the brief too.

    A look-up of a book the catalog does not hold is left out and counted in the rationale
    (``_look_ups``). What counts as a miss is a wrong or shortened id, and a book the turn's catalog
    results held that the Critic named in a way that opens nothing.

    Limit: a held book whose title the Critic got wrong is taken for one the catalog does not hold.

    Args:
        record: What the case did.
        case: The case.

    Returns:
        A float in [0, 1], or None when the Critic looked nothing up.
    """
    calls, note = _look_ups(record, case)
    if not calls:
        return Score(None, "the Critic looked no book up" + note)
    found = sum(opened for _call, opened in calls)
    missed = dict.fromkeys(repr(str(call.args.get("work_id"))) for call, opened in calls if not opened)
    named = "" if case.reader in _REAL_READERS or not missed else f", not {', '.join(missed)}"
    look_ups = _count(len(calls), "look-up")
    return Score(found / len(calls), f"{found} of {look_ups} of the Critic's opened a book{named}{note}")


def _is_work_id(value: Any) -> bool:
    try:
        UUID(str(value))
    except ValueError:
        return False
    return True


def critic_look_ups_by_id(record: CaseRecord, case: Case) -> Score:
    """Share of the Critic's ``get_work_details`` calls that gave a work id, not a title.

    A count of what happened (GH #182). The brief lists the turn's books with their ids. Without it
    the Critic has only the ids the Librarian chose to write or its own search returned, and passes
    titles for the rest. So a rise says that the Critic works from the list.

    Limits: it does not say which list an id came from, nor that the id opened a book
    (``critic_look_ups_found`` does).

    Args:
        record: What the case did.
        case: The case.

    Returns:
        A float in [0, 1], or None when the Critic looked nothing up.
    """
    calls, note = _look_ups(record, case)
    if not calls:
        return Score(None, "the Critic looked no book up" + note)
    by_id = sum(_is_work_id(call.args.get("work_id")) for call, _opened in calls)
    look_ups = _count(len(calls), "look-up")
    return Score(by_id / len(calls), f"{by_id} of {look_ups} of the Critic's gave a work id{note}")


def _asked_for(call: ToolCall) -> int:
    """How many books a search was asked for: its ``limit``, or the tools' default."""
    try:
        return int(float(call.args.get("limit")))  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        return SEARCH_LIMIT


def critic_short_searches(record: CaseRecord, case: Case) -> Score:
    """Share of the Critic's searches that returned fewer than half of the books asked for, or none.

    A count of what happened, reported and not deciding (GH #182). The brief makes the Critic's
    searches stricter, and one that gains several exclusions can come back with few books
    (ADR-116). Asked for is the call's ``limit``, or the tools' default of ``SEARCH_LIMIT``. A
    search whose result could not be read is left out.

    Limits: a short list can be the right one, when little in the catalog is left after what the
    reader avoids. And the Critic searches in few cases, so read the count in the rationale.

    Args:
        record: What the case did.
        case: The case.

    Returns:
        A float in [0, 1], or None when no search of the Critic's could be read.
    """
    calls, note = _searches(record, case, CRITIC_AGENT)
    lists = [(_asked_for(call), _candidate_rows(call)) for call in calls]
    counts = [(asked, len(rows)) for asked, rows in lists if rows is not None]
    if unreadable := len(lists) - len(counts):
        note = f"; {_count_searches(unreadable)} with an unreadable result left out" + note
    if not counts:
        return Score(None, "no search of the Critic's returned a list that could be read" + note)
    short = [found for asked, found in counts if 2 * found < asked]
    return Score(
        len(short) / len(counts),
        f"{len(short)} of the Critic's {_count_searches(len(counts))} returned under half of the books asked for,"
        f" {short.count(0)} of them none{note}",
    )


_NO_BRIEF = "no step kept a brief (CHAT_AGENT_BRIEF off, or a record from before it)"


def brief_applied(record: CaseRecord, case: Case) -> Score:
    """Code did its part of the brief: every helper got its block, and every search of the Critic's the exclusions.

    **This proves the wiring and nothing about a model.** With ``CHAT_AGENT_BRIEF`` on it holds by
    construction, so a failure is a fault in the code or in what the eval records, and a pass is no
    evidence that anyone used the brief. In each step that kept one:

    * a request handed to the Critic or the Explorer carries the block's header, and so does one to
      the Analyst once an earlier step presented books (before that there is nothing to tell it);
    * each search of the Critic's left out everything that the searches of the Librarian's noted
      before it had left out, tropes as tropes and styles as styles;
    * each search the Critic made is in the brief.

    Not checkable without a brief, so the row has a level on the side with the switch on and no
    difference to read.

    Args:
        record: What the case did.
        case: The case.

    Returns:
        Pass, fail naming the step and what was missing, or None when no step kept a brief.
    """
    offered = False
    items: list[_Item] = []
    for number, step, _expect in _message_steps(record, case):
        if step is None:
            items.append((None, f"step {number}: not run"))
            continue
        reason = _unusable(step, case.reader)
        if reason:
            items.append((None, reason))
            continue
        told = {CRITIC_AGENT, EXPLORER_AGENT, *([ANALYST_AGENT] if offered else [])}
        offered = offered or bool(step.picks)
        if step.searches is None:
            continue
        where = f"step {step.index}"
        for call in (c for c in step.tool_calls if c.name in told):
            if BLOCK_HEADER in str(call.args.get("request")):
                items.append((True, ""))
            else:
                items.append((False, f"{where}: the {call.name} was handed a request without its block"))
        tropes: set[str] = set()
        styles: set[str] = set()
        for search in step.searches:
            left_out = {_words(t) for t in search.exclude_tropes}, {_words(t) for t in search.exclude_styles}
            if search.agent == LIBRARIAN_AGENT:
                tropes |= left_out[0]
                styles |= left_out[1]
            elif search.agent == CRITIC_AGENT:
                lacks = len(tropes - left_out[0]) + len(styles - left_out[1])
                if lacks:
                    what = f"{_count(lacks, 'exclusion')} of the Librarian's"
                    items.append((False, f"{where}: a {search.tool} of the Critic's lacks {what}"))
                else:
                    items.append((True, ""))
        if missing := _not_noted(step):
            verb = "is" if missing == 1 else "are"
            items.append((False, f"{where}: {_count_searches(missing)} of the Critic's {verb} not in the brief"))
    return _tally(items, _NO_BRIEF)


def genres_not_moved_up(record: CaseRecord, case: Case) -> Score:
    """Share of the searches that named a genre in which one was passed over, being a kind to avoid.

    A count of what happened, reported and not deciding (GH #182, ADR-116): with the brief and genre
    search both on, a genre the agent asked for is not moved up when the same search is told to
    leave that kind out. Whether that was right is for a reader of the rationale to say, which names
    the genre and the exclusions for a made-up reader: "Fantasy" beside "fantasy elements" is,
    "Mystery" beside "cozy mystery" would not be.

    Limits: not checkable without genre search, so it is empty in a comparison of the brief alone
    (``evals/configs/agent-brief.toml``). ``genres_to_search`` counts a passed-over genre as named,
    and ``candidates_in_wanted_genres`` counts the books of a search left with no genre as outside
    the kind.

    Args:
        record: What the case did.
        case: The case.

    Returns:
        A float in [0, 1], or None when no step kept a brief or no search named a genre.
    """
    steps, left_out = _graded_steps(record, case)
    note = _left_out(len(left_out))
    briefed = [step for step in steps if step.searches is not None]
    if not briefed:
        return Score(None, _NO_BRIEF + note)
    asking = sum(1 for s in briefed for c in s.tool_calls if c.name in SEARCH_TOOLS and _genres_named(c))
    if not asking:
        return Score(None, "no search named a genre" + note)
    stopped = [search for step in briefed for search in step.searches or () if search.not_moved_up]
    shown = dict.fromkeys(
        f"{', '.join(s.not_moved_up)}, left out for {', '.join(map(repr, (*s.exclude_tropes, *s.exclude_styles)))}"
        for s in stopped
    )
    named = "" if case.reader in _REAL_READERS or not shown else f" ({'; '.join(shown)})"
    return Score(
        len(stopped) / asking,
        f"{len(stopped)} of {_count_searches(asking)} that named a genre passed one over{named}{note}",
    )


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


def _decoded(result: Any) -> dict | None:
    """A tool's result as a dict, a JSON string decoded; None for anything else."""
    if isinstance(result, str):
        try:
            result = json.loads(result)
        except ValueError:
            return None
    return result if isinstance(result, dict) else None


def _search_result(call: ToolCall) -> dict | None:
    """A search call's result as recorded (``_decoded``); None for another tool or shape."""
    return _decoded(call.result) if call.name in _CANDIDATE_LISTS else None


def _candidate_rows(call: ToolCall) -> list[dict] | None:
    """The rows a search call returned; None when they cannot be read (``candidate_ids``)."""
    rows = (_search_result(call) or {}).get(_CANDIDATE_LISTS.get(call.name))
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        return None
    return rows


def candidate_ids(call: ToolCall) -> list[str] | None:
    """The work ids a ``get_recommendation_candidates`` or ``search_internal_database`` call returned.

    ``search_internal_database`` returns a list of rows, which ADK records as
    ``{"result": [{"id": ...}, ...]}``; ``get_recommendation_candidates`` returns
    ``{"candidates": [{"id": ...}, ...], ...}``. A result stored as a JSON string is decoded first.

    Args:
        call: A tool call from a turn record.

    Returns:
        The ids in the order returned; None for another tool or a result that cannot be read
        (an error, an unexpected shape, a row without a string id). Never raises.
    """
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
    calls = [c for s in steps for c in s.tool_calls if c.name in SEARCH_TOOLS]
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
        includes_new,
        pick_count,
        presented,
        tools_expected,
        constraints_to_search,
        no_unasked_exclusions,
        constraints_in_picks,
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
        critic_own_targets,
        critic_targets_named,
        critic_exclusions_asked,
        critic_look_ups_found,
        critic_look_ups_by_id,
        critic_short_searches,
        brief_applied,
        genres_not_moved_up,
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
        ``search_queries_per_step`` (searches billed), ``cost_usd_per_step``,
        ``seconds_per_step``. Empty when the case has no message step.
    """
    steps = [s for s in record.steps if s.kind == "message"]
    if not steps:
        return {}
    model_calls = [m for s in steps for m in s.model_calls]
    costs = [price_call(m, prices) for m in model_calls]
    searches = sum(c.searches for c in costs)
    n = len(steps)
    return {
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
