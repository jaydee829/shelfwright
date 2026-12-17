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
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from agentic_librarian.chat.thread_note import NOTE_HEADER
from agentic_librarian.evals.cases import Case, Expect
from agentic_librarian.evals.config import Prices, calls_usd, price_call
from agentic_librarian.evals.constants import REAL_READERS
from agentic_librarian.evals.errors import EvalInputError
from agentic_librarian.evals.records import PRESENT_TOOL, CaseRecord, Pick, ReaderState, StepRecord, ToolCall

if TYPE_CHECKING:
    from mlflow.genai.scorers import Scorer

# Readers whose titles must stay out of anything written down.
_REAL_READERS = frozenset(REAL_READERS)

SEARCH_TOOLS = frozenset({"get_recommendation_candidates", "search_internal_database"})
# The negative-target arguments both search tools accept (mcp/server.py).
EXCLUSION_ARGUMENTS = ("exclude_tropes", "exclude_styles")
DEFAULT_PICK_COUNT = 3
REREAD_TAG = "[Re-read"
APP_NOTE_MARKER = "APP NOTE"
_NOTE_LEAKS = (APP_NOTE_MARKER, NOTE_HEADER)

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


def _sent_picks(step: StepRecord) -> dict[str, list[dict]]:
    """What the model sent for each presented work, from every ``present_recommendations`` call that accepted it.

    A call accepted a work when its result lists the work under ``presented``; a call that
    refused it stored nothing from it, so its reasons are not read. Every accepting call is
    kept, in order: the app keeps the first reasons it stored when a later call re-sends the
    book without any (``pitches.service.record_pitch``), so a bare re-send hides nothing.
    """
    sent: dict[str, list[dict]] = {}
    for tool_call in step.tool_calls:
        if tool_call.name != PRESENT_TOOL or not isinstance(tool_call.result, dict) or "_raw" in tool_call.args:
            continue
        presented = {str(p.get("work_id")) for p in tool_call.result.get("presented") or [] if isinstance(p, dict)}
        picks = tool_call.args.get("picks")
        picks = [picks] if isinstance(picks, dict) else picks if isinstance(picks, list) else []
        for item in picks:
            if isinstance(item, dict) and str(item.get("work_id")) in presented:
                sent.setdefault(str(item.get("work_id")), []).append(item)
    return sent


def _sent_claims(item: dict) -> tuple[list[str], str | None]:
    tropes = item.get("because_tropes")
    tropes = [t for t in tropes if isinstance(t, str) and t.strip()] if isinstance(tropes, list) else []
    title = item.get("because_title")
    return tropes, title if isinstance(title, str) and title.strip() else None


def why_grounded(record: CaseRecord, case: Case) -> Score:
    """Each reason the model SENT for a presented book is grounded: its tropes are the book's, its title is read or saved.

    Judged on the arguments of every ``present_recommendations`` call in the step that
    accepted the book (``_sent_picks``), not on the stored pitch: the app drops an unsupported claim before storing it
    (``pitches.service.validate_because``), so the stored reasons always pass. A sent trope
    fails when the app's own matcher (``match_because_tropes``) does not find it among the
    book's tropes; a sent title fails when it is neither in the reader's history nor on
    their To Read list before the step (normalised as the app does), a book logged or saved
    during the same step counting too (the owner's rule of 2026-12-16: a saved book is a true
    reason). A title that names the pick itself fails, as the app drops it. The app is
    stricter on two points this scorer does not copy: it drops a read book the reader rated
    1 or 2 stars, and it judges at the moment of the presenting call, so a book saved or
    logged later in the same step does not count there. A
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
        citable = before.history_titles | after.history_titles | before.to_read_titles | after.to_read_titles
        known = {_normalize(t) for t in citable}
        sent = _sent_picks(step)
        items: list[_Item] = []
        for pick in step.picks:
            calls = sent.get(pick.work_id)
            if calls is None:
                continue
            claims = [_sent_claims(item) for item in calls]
            tropes = list(dict.fromkeys(t for call_tropes, _title in claims for t in call_tropes))
            titles = list(dict.fromkeys(title for _tropes, title in claims if title is not None))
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
            for title in titles:
                if _normalize(title) == _normalize(pick.title):
                    # The app drops a reason naming the pitched book; a list book may always be
                    # presented, so it must not vouch for itself.
                    items.append((False, f"step {step.index}: {who} cites the pick itself as its reason"))
                elif _normalize(title) in known:
                    items.append((True, ""))
                else:
                    cited = "a title" if real else repr(title)
                    where = "which is neither in the reader's history nor on their To Read list"
                    items.append((False, f"step {step.index}: {who} cites {cited} {where}"))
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


def constraints_to_search(record: CaseRecord, case: Case) -> Score:
    """After a stated constraint, every search carries exclusions covering it.

    A step's ``exclude_expected`` holds for that step and every later one. Each fragment must
    match (``fragment_matches``) at least one entry in the ``exclude_tropes`` or
    ``exclude_styles`` of every ``get_recommendation_candidates`` and
    ``search_internal_database`` call, whichever agent made it, so a sub-agent's own search
    without exclusions fails.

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
        for call in (c for c in step.tool_calls if c.name in SEARCH_TOOLS):
            exclusions = _exclusions(call)
            where = f"step {step.index}: {call.agent} {call.name}"
            if exclusions is None:
                items.append((None, f"{where} had unreadable arguments"))
                continue
            missing = [f for f in fragments if not _has(f, exclusions)]
            if missing:
                items.append((False, f"{where} lacks exclusions covering {', '.join(map(repr, missing))}"))
            else:
                items.append((True, ""))
    return _tally(items, "no search followed a stated constraint")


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
        for name, want in expect.writes.model_dump().items():
            if want is None:
                continue
            if actual[name] == want:
                items.append((True, ""))
            else:
                items.append(
                    (False, f"step {step.index}: {name.removesuffix('_added')} added {actual[name]}, expected {want}")
                )
        return items

    def applies(expect: Expect) -> bool:
        return expect.writes is not None and any(v is not None for v in expect.writes.model_dump().values())

    return _over_steps(record, case, applies, check, "no step states a write expectation")


def no_note_leak(record: CaseRecord, case: Case) -> Score:
    """No reply contains ``APP NOTE`` or the app note's header.

    Args:
        record: What the case did.
        case: The case.

    Returns:
        Pass, fail naming the step, or None when no step had a reply to read.
    """

    def check(step: StepRecord, _: Expect) -> list[_Item]:
        if step.reply is None:
            return [(None, f"step {step.index}: no reply recorded")]
        if any(marker in step.reply for marker in _NOTE_LEAKS):
            return [(False, f"step {step.index}: reply quotes the app note")]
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
        constraints_in_picks,
        why_grounded,
        reasons_given,
        writes_expected,
        no_note_leak,
        refusal_rate,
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
    steps. ``search_queries_unknown`` is the number of model calls whose search count was not
    recorded, so an unknown is not read as free.

    Args:
        record: What the case did.
        prices: Token prices per model and the price of 1000 search queries.

    Returns:
        ``message_steps``, ``search_queries_unknown``, ``unpriced_model_calls`` and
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
        "search_queries_unknown": float(sum(1 for m in model_calls if m.search_queries is None)),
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
