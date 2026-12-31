"""What the searches for books did over a whole run, for the report (GH #347, ADR-127). Pure.

``find_books`` leaves a record of every search in counts and seconds (``ideas/record.py``). Most of it has no
counterpart without ``CHAT_IDEAS``, so a comparison has nothing to set it against, and it says more about a run
than about a case: how often the web named a book, why its books fell, which part was late, how long each took.
So it is added up here and shown as levels, with nothing called better or worse.

**Code's part and the Librarian's stand apart.** What code put back, dropped or left out is code's. What was passed on
and what was shown to the reader is the Librarian's.

It writes counts and seconds and no title, so the real readers' cases may be in them. The one exception names books of
made-up readers' cases: what the web's pages said of a shown book that may be what the reader refuses. A pattern
cannot tell "a romance" from "hardly a romance", and only one side of a comparison has such words, so they judge nothing
and are there to be read.
"""

from __future__ import annotations

import statistics
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from agentic_librarian.evals.cases import Case
from agentic_librarian.evals.constants import REAL_READERS
from agentic_librarian.evals.idea_searches import IdeaSearch, denies, idea_searches, says
from agentic_librarian.evals.records import CaseRecord, StepRecord

# The parts of a search in the order they run (ideas/cycle.py). "whole" is the search from call to answer.
_PARTS = ("prepare", "analyst", "catalog", "web", "look_up", "one_look_up", "search", "critic", "whole")
_PART_NAMES = {
    "prepare": "Names of the catalog and reading profile",
    "analyst": "Three ideas",
    "catalog": "Our catalog",
    "web": "The web (slowest of the three)",
    "look_up": "Looking up what was found outside (slowest of the three)",
    "one_look_up": "One look-up",
    "search": "Catalog, web and look-ups together",
    "critic": "The Critic",
    "whole": "The whole search",
}
# How the answer names a source of a book found outside our catalog (ideas/scouts.NAMES, `from` in the answer).
_OUTSIDE = ("the web", "Hardcover", "Open Library")
# The finding scouts' sources as the record names them (ideas/scouts.WEB, HARDCOVER, OPEN_LIBRARY), and in words.
_SOURCES = ("web", "hardcover", "open_library")
_SOURCE_NAMES = {"web": "The web", "hardcover": "Hardcover", "open_library": "Open Library"}
# The Critic's five reasons (ideas/critic.REASONS), in words.
_REASON_NAMES = {
    "refused": "it has what the reader refuses",
    "not_asked": "it is not what they asked for",
    "not_the_idea": "not the idea's kind of book",
    "disliked_kind": "a kind they rate low",
    "later_volume": "a later volume",
}
_ROLES = ("scouts", "look_ups")
_OUTCOMES = ("sent", "refused", "failed")


@dataclass
class CriticTotals:
    """What the Critic's step did over a set of records (``Record.critic``, ADR-130). None of it better or worse.

    Attributes:
        searches: Searches with the step: it was asked, or would have been and was late.
        judged: Of those, the ones its answer was read for.
        books: Books it was given.
        kept: Books it judged and kept.
        unchecked: Books that came back unchecked.
        unchecked_why: Those by why: no answer, it threw out every book, its answer did not judge them, or it wanted
            them out for a reason that names no entry (or a later volume, when the reader's series could not be read).
        not_judged: Books its answer did not judge.
        left_out: Books left out, by reason.
        web_left_out: Of those, books found outside the catalog alone.
        finds_left_out: Of those, books found outside, whether or not the catalog search found them as well.
        stretch_left_out: Of those, books of the stretch.
        overruled: Reasons it gave that did not count.
        threw_out_all: Answers that wanted every book out.
        moved_searches: Answers whose order within an idea differed from code's.
        moved_books: Books that stood elsewhere for it.
        seconds: Its seconds, one value an answer.
        late: Searches in which it did not answer in time.
        failed: Searches in which it failed.
        taste_unread: Searches in which the reader's ratings and "Not for me" could not be read.
        series_unread: Searches in which the reader's unlinked series could not be read.
    """

    searches: int = 0
    judged: int = 0
    books: int = 0
    kept: int = 0
    unchecked: int = 0
    unchecked_why: Counter[str] = field(default_factory=Counter)
    not_judged: int = 0
    left_out: Counter[str] = field(default_factory=Counter)
    web_left_out: int = 0
    finds_left_out: int = 0
    stretch_left_out: int = 0
    overruled: int = 0
    threw_out_all: int = 0
    moved_searches: int = 0
    moved_books: int = 0
    seconds: list[float] = field(default_factory=list)
    late: int = 0
    failed: int = 0
    taste_unread: int = 0
    series_unread: int = 0


@dataclass
class ScoutTotals:
    """What the finding scouts did over a set of records (ADR-131). None of it better or worse.

    Attributes:
        searches: Searches with the scouts.
        asked: Ideas each source was asked for (`asked` in the record: a request was sent).
        ideas_named: Ideas each source named at least one book for.
        books_named: Books each source named.
        problems: (source, ``late`` | ``failed`` | ``not_asked``) for each idea it hit.
        why_not: (source, ``no_words`` | ``new_releases``) for each idea it was not asked for, by design.
        new_release_ideas: Ideas of a request for new books.
        none_matched: Of those, ideas for which Hardcover had no new release of the kind.
        words: Who chose the search words, idea by idea: ``analyst``, ``rules`` or ``none``.
        merged: Books on the merged lists.
        named_by_two: Of those, books more than one source named.
        not_looked_up: Books of the merged lists left unlooked-up.
        kept_from: Kept finds that each source had named.
        kept_by_two: Kept finds that more than one source had named.
        shown_from: Books handed over that were found outside the catalog, by the source that named them.
        hardcover: Hardcover's requests by role (``scouts``, ``look_ups``) and outcome (sent, refused, failed).
        open_library_requests: Open Library's requests: one each time it was asked.
        seconds: Each source's seconds, one value an idea it answered for.
    """

    searches: int = 0
    asked: Counter[str] = field(default_factory=Counter)
    ideas_named: Counter[str] = field(default_factory=Counter)
    books_named: Counter[str] = field(default_factory=Counter)
    problems: Counter[tuple[str, str]] = field(default_factory=Counter)
    why_not: Counter[tuple[str, str]] = field(default_factory=Counter)
    new_release_ideas: int = 0
    none_matched: int = 0
    words: Counter[str] = field(default_factory=Counter)
    merged: int = 0
    named_by_two: int = 0
    not_looked_up: int = 0
    kept_from: Counter[str] = field(default_factory=Counter)
    kept_by_two: int = 0
    shown_from: Counter[str] = field(default_factory=Counter)
    hardcover: dict[str, dict[str, int]] = field(default_factory=dict)
    open_library_requests: int = 0
    seconds: dict[str, list[float]] = field(default_factory=lambda: defaultdict(list))


@dataclass
class SearchTotals:
    """What the searches of a set of records did.

    Attributes:
        turns: Message steps with at least one search.
        searches: Searches that ran.
        refused_searches: Calls past the most a turn may have, which search nothing.
        without_ideas: Searches with no idea to go by, answered by today's search of the catalog.
        ideas_refused: Ideas that code dropped, because they were themselves what the reader refuses.
        ideas: Ideas by their reach.
        beyond_profile: Ideas that go beyond the profile, by the search's own count.
        web_asked: Ideas the web was asked for.
        web_named: Of those, how many got at least one title back.
        titles_named: Titles the web named.
        looked_up: Titles that were looked up.
        kept: Finds that may be offered, by whether they are new to the catalog or known.
        untold: Of those, how many do not stand in the answer as found outside, and were not left out by the Critic. The
            app promises every other one of them (ADR-124, ADR-130).
        left_out_beyond: Searches whose Critic says it left out more finds than were kept and not named: a record the
            product should not write, said rather than counted as none.
        look_ups: The seconds of each look-up.
        without_genres: New books that the sources gave no genre for, a sign that a source had refused us.
        dropped: Finds that fell, by reason.
        put_back: Refusals that the Analyst had dropped and code put back.
        unsettled: Things that were both asked for and refused, which the Librarian was told of.
        collisions_held: Refusals that a wish named and that held for the whole reply, because the reader's latest
            message did not plainly ask for the thing (ADR-143). Each refusal once a turn: the search records count it
            only in the first search of the turn where it collided.
        collisions_asked: Such refusals questioned instead (held, and the Librarian asked), as that message asked for
            the thing.
        collisions_given_up: Such refusals given up at once (ADR-124: the Librarian passed it, a wish is that thing,
            and the message asks for it), which asks nobody.
        passed_on: Refusals the Librarian passed on.
        handed: Books handed over to present, in reserve, and found outside the catalog alone.
        shown_from_web: Presented books that were found outside the catalog alone: by the web, or by a finding scout.
        late: Parts that did not answer in time.
        failed: Parts that broke off.
        seconds: Each part's seconds, one value a search.
        unusable: Helpers' answers that could not be used, by helper and problem.
        assumed: Helper calls whose cost is an assumption, because no usage row told it.
        unrecorded: Searches that left no record on their span.
        critic: What the Critic's step did.
        scouts: What the finding scouts did.
    """

    turns: int = 0
    searches: int = 0
    refused_searches: int = 0
    without_ideas: int = 0
    ideas_refused: int = 0
    ideas: Counter[str] = field(default_factory=Counter)
    beyond_profile: int = 0
    web_asked: int = 0
    web_named: int = 0
    titles_named: int = 0
    looked_up: int = 0
    kept: Counter[str] = field(default_factory=Counter)
    untold: int = 0
    left_out_beyond: int = 0
    look_ups: list[float] = field(default_factory=list)
    without_genres: int = 0
    dropped: Counter[str] = field(default_factory=Counter)
    put_back: int = 0
    unsettled: int = 0
    collisions_held: int = 0
    collisions_asked: int = 0
    collisions_given_up: int = 0
    passed_on: int = 0
    handed: Counter[str] = field(default_factory=Counter)
    shown_from_web: int = 0
    late: Counter[str] = field(default_factory=Counter)
    failed: Counter[str] = field(default_factory=Counter)
    seconds: dict[str, list[float]] = field(default_factory=lambda: defaultdict(list))
    unusable: Counter[str] = field(default_factory=Counter)
    assumed: int = 0
    unrecorded: int = 0
    critic: CriticTotals = field(default_factory=CriticTotals)
    scouts: ScoutTotals = field(default_factory=ScoutTotals)


def _part(name: str) -> str:
    """A part without the number of its idea: "web_2" is "web"."""
    return name.rstrip("0123456789").rstrip("_")


def _add_idea(totals: SearchTotals, idea: dict) -> None:
    totals.ideas[str(idea.get("reach"))] += 1
    totals.beyond_profile += idea.get("beyond_profile") is True
    if "web_named" not in idea:
        return  # the search broke off before the web was asked
    named = int(idea.get("web_named") or 0)
    totals.web_named += named > 0
    totals.titles_named += named
    totals.looked_up += int(idea.get("looked_up") or 0)
    totals.dropped.update({str(why): int(n) for why, n in (idea.get("dropped") or {}).items()})
    if idea.get("kept"):
        totals.kept[str(idea["kept"])] += 1
    for one in idea.get("look_ups") or ():
        totals.look_ups.append(float(one.get("seconds") or 0))
        totals.without_genres += one.get("genres") == 0


def _add_search(totals: SearchTotals, search: IdeaSearch) -> None:
    totals.passed_on += len(search.avoid or ())
    for helper in search.call.helpers:
        if helper.problem is not None:
            totals.unusable[f"{helper.helper}: {helper.problem}"] += 1
    did = search.did
    if not did:
        nothing = isinstance(search.call.result, dict) and "to_avoid" not in search.call.result
        totals.refused_searches += nothing
        totals.unrecorded += not nothing
        return
    totals.searches += 1
    ideas = [idea for idea in did.get("ideas") or () if isinstance(idea, dict)]
    totals.without_ideas += not ideas
    for idea in ideas:
        _add_idea(totals, idea)
    # What was sent, by the questions that reached a helper: with too little time left the search notes an idea and
    # asks nobody. A record without them (an older one) counts the ideas the web was noted for.
    noted = sum("web_named" in idea for idea in ideas)
    totals.web_asked += len(search.web) if search.call.helpers else noted
    # A kept find stands in the answer under the sources that named it; one the Critic left out does not stand there.
    told = sum(any(source in str(row.get("from")) for source in _OUTSIDE) for row in search.books)
    critic = did.get("critic") if isinstance(did.get("critic"), dict) else {}
    left_out = _number(critic.get("finds_left_out", critic.get("web_left_out")))
    missing = sum(bool(idea.get("kept")) + len(idea.get("also_kept") or ()) for idea in ideas) - told
    totals.untold += max(missing - left_out, 0)
    totals.left_out_beyond += left_out > max(missing, 0)
    if "critic" in did:
        _add_critic(totals.critic, critic, did)
    if any("scouts" in idea for idea in ideas):
        _add_scouts(totals.scouts, ideas, did)
    asked = did.get("request") or {}
    totals.put_back += int(asked.get("refusals_put_back") or 0)
    totals.unsettled += int(asked.get("unsettled") or 0)
    totals.collisions_held += _number(asked.get("collisions_held"))
    totals.collisions_asked += _number(asked.get("collisions_asked"))
    totals.collisions_given_up += _number(asked.get("collisions_given_up"))
    totals.ideas_refused += int(asked.get("ideas_refused") or 0)
    books = did.get("books") or {}
    totals.handed.update({name: int(books.get(name) or 0) for name in ("presented", "in_reserve", "from_web_alone")})
    totals.late.update(_part(str(name)) for name in did.get("late") or ())
    totals.failed.update(_part(str(name)) for name in did.get("failed") or ())
    for part, seconds in (did.get("seconds") or {}).items():
        totals.seconds[str(part)].append(float(seconds))


def _number(value: Any) -> int:
    """A count of the record's; anything else counts as none."""
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _found_outside_alone(row: Mapping[str, Any]) -> bool:
    said = str(row.get("from"))
    return "our catalog" not in said and any(source in said for source in _OUTSIDE)


def _shown_from_web(step: StepRecord, searches: list[IdeaSearch]) -> int:
    """Presented books found outside the catalog alone, by whichever source: the record's `from_web_alone` counts
    the scouts' finds as well, so the count of those shown has to."""
    outside = {str(row.get("work_id")) for search in searches for row in search.books if _found_outside_alone(row)}
    return sum(pick.work_id in outside for pick in step.picks)


def _add_critic(totals: CriticTotals, critic: Mapping[str, Any], did: Mapping[str, Any]) -> None:
    totals.searches += 1
    late, failed = ("critic" in (did.get(name) or ()) for name in ("late", "failed"))
    totals.late += late
    totals.failed += failed
    missed = [*(did.get("late") or ()), *(did.get("failed") or ())]
    totals.taste_unread += "taste" in missed
    totals.series_unread += "unplaced" in missed
    seconds = (did.get("seconds") or {}).get("critic")
    if isinstance(seconds, (int, float)) and not isinstance(seconds, bool):
        totals.seconds.append(float(seconds))
    books, unchecked = _number(critic.get("books")), _number(critic.get("unchecked"))
    totals.books += books
    totals.unchecked += unchecked
    if "left_out" not in critic:  # no answer that could be read: every book came back unchecked
        totals.unchecked_why["no answer"] += unchecked
        return
    totals.judged += 1
    totals.kept += _number(critic.get("kept"))
    reasons = critic.get("left_out") if isinstance(critic.get("left_out"), dict) else {}
    totals.left_out.update({str(why): _number(n) for why, n in reasons.items()})
    for name in ("web_left_out", "finds_left_out", "stretch_left_out", "overruled", "not_judged"):
        setattr(totals, name, getattr(totals, name) + _number(critic.get(name)))
    moved = _number(critic.get("moved"))
    totals.moved_searches += moved > 0
    totals.moved_books += moved
    if critic.get("threw_out_all") is True:
        totals.threw_out_all += 1
        totals.unchecked_why["threw out every book"] += unchecked
        return
    not_judged = min(_number(critic.get("not_judged")), unchecked)
    totals.unchecked_why["not judged"] += not_judged
    totals.unchecked_why["no entry"] += unchecked - not_judged


def _add_scouts(totals: ScoutTotals, ideas: list[dict], did: Mapping[str, Any]) -> None:
    totals.searches += 1
    for idea in ideas:
        words = idea.get("words")
        if "words" in idea:
            totals.words[words if words in ("analyst", "rules") else "none"] += 1
        sources = idea.get("scouts") if isinstance(idea.get("scouts"), dict) else {}
        for source in _SOURCES:
            entry = sources.get(source)
            if not isinstance(entry, dict):
                continue
            named = _number(entry.get("named"))
            totals.asked[source] += entry.get("asked") is True
            totals.ideas_named[source] += named > 0
            totals.books_named[source] += named
            if entry.get("problem") in ("late", "failed", "not_asked"):
                totals.problems[(source, entry["problem"])] += 1
            if entry.get("why") in ("no_words", "new_releases"):
                totals.why_not[(source, entry["why"])] += 1
            if isinstance(entry.get("seconds"), (int, float)) and not isinstance(entry.get("seconds"), bool):
                totals.seconds[source].append(float(entry["seconds"]))
        if isinstance(sources.get("open_library"), dict) and sources["open_library"].get("why") == "new_releases":
            totals.new_release_ideas += 1
            hardcover = sources.get("hardcover")
            totals.none_matched += isinstance(hardcover, dict) and hardcover.get("why") == "none_matched"
        totals.merged += _number(idea.get("merged"))
        totals.named_by_two += _number(idea.get("named_by_two"))
        totals.not_looked_up += _number(idea.get("not_looked_up"))
        kept_from = idea.get("kept_from") if isinstance(idea.get("kept_from"), list) else []
        also = idea.get("also_kept_from") if isinstance(idea.get("also_kept_from"), list) else []
        for sources in [kept_from, *(entry for entry in also if isinstance(entry, list))]:
            totals.kept_from.update(str(source) for source in sources)
            totals.kept_by_two += len(sources) > 1
    totals.open_library_requests = totals.asked["open_library"]
    outside = (did.get("books") or {}).get("from_outside")
    if isinstance(outside, dict):
        totals.shown_from.update({str(source): _number(n) for source, n in outside.items()})
    hardcover = did.get("hardcover") if isinstance(did.get("hardcover"), dict) else {}
    for role in _ROLES:
        counts = hardcover.get(role) if isinstance(hardcover.get(role), dict) else {}
        if not counts:
            continue
        held = totals.hardcover.setdefault(role, dict.fromkeys(_OUTCOMES, 0))
        for outcome in _OUTCOMES:
            held[outcome] += _number(counts.get(outcome))


def search_totals(records: Iterable[CaseRecord]) -> SearchTotals:
    """Add up what every search for books did.

    Args:
        records: The records of a run, or of several repeats of one configuration.
    """
    totals = SearchTotals()
    for record in records:
        for step in record.steps:
            totals.assumed += sum(call.assumed for call in step.model_calls)
            searches = idea_searches(step)
            if not searches:
                continue
            totals.turns += 1
            for search in searches:
                _add_search(totals, search)
            totals.shown_from_web += _shown_from_web(step, searches)
    return totals


def _of(part: int, whole: int) -> str:
    return f"{part} of {whole} ({part / whole:.0%})" if whole else "0"


def _listed(counts: Counter[str]) -> str:
    return ", ".join(f"{name.replace('_', ' ')} {n}" for name, n in counts.most_common() if n) or "none"


def _pages_to_read(records: Iterable[CaseRecord], cases: Mapping[str, Case]) -> list[str]:
    """One line for each shown book whose web pages hold a word that the case does not want told of."""
    lines: list[str] = []
    hidden = 0
    for record in records:
        case = cases.get(record.case_id)
        for step, scripted in zip(record.steps, case.steps if case else (), strict=False):
            spec = scripted.expect.picks if scripted.expect else None
            if spec is None or not spec.must_not_tell_of:
                continue
            shown = {pick.work_id for pick in step.picks}
            rows = {str(r.get("work_id")): r for search in idea_searches(step) for r in search.books}
            for work_id, row in rows.items():
                pages = " ".join(str(row.get("pages_say") or "").split())
                told = list(says(spec.must_not_tell_of, pages)) if work_id in shown else []
                if not told:
                    continue
                if record.reader in REAL_READERS:
                    hidden += 1
                    continue
                words = ", ".join(map(repr, told))
                lines.append(f'- {record.case_id}, step {step.index}, {row.get("title")}: {words} in "{pages}"')
    if hidden:
        lines.append(f"- {hidden} book{'' if hidden == 1 else 's'} of a real reader's case, not named here")
    return lines


def _denials_to_read(records: Iterable[CaseRecord], cases: Mapping[str, Case]) -> list[str]:
    """One line for each shown book whose description, or web pages, name a refused word that the rule reads as denied.
    On either side: no denial passes in silence, since a rule that reads words can take a telling for one."""
    lines: list[str] = []
    hidden = 0
    for record in records:
        case = cases.get(record.case_id)
        for step, scripted in zip(record.steps, case.steps if case else (), strict=False):
            spec = scripted.expect.picks if scripted.expect else None
            if spec is None or not spec.must_not_tell_of:
                continue
            pages = {str(r.get("work_id")): str(r.get("pages_say") or "") for s in idea_searches(step) for r in s.books}
            for pick in step.picks:
                for text in (pick.description or "", pages.get(pick.work_id, "")):
                    text = " ".join(text.split())
                    denied = list(denies(spec.must_not_tell_of, text))
                    if not denied:
                        continue
                    if record.reader in REAL_READERS:
                        hidden += 1
                        continue
                    words = ", ".join(map(repr, denied))
                    lines.append(f'- {record.case_id}, step {step.index}, {pick.title}: {words} in "{text}"')
    if hidden:
        lines.append(f"- {hidden} book{'' if hidden == 1 else 's'} of a real reader's case, not named here")
    return lines


def _denials_section(records: list[CaseRecord], cases: Mapping[str, Case]) -> list[str]:
    to_read = _denials_to_read(records, cases)
    if not to_read:
        return []
    return [
        "",
        "Shown books whose description denies what the reader refuses, as the rule reads it. Read each one: a denial"
        " the rule takes wrongly would pass a book that has it:",
        "",
        *to_read,
    ]


def ideas_markdown(records: Iterable[CaseRecord], cases: Mapping[str, Case]) -> list[str]:
    """The section of the run report about the searches for books; empty when there was none.

    Args:
        records: The records of a run, or of several repeats of one configuration.
        cases: The cases by id, for what each reader refuses.
    """
    records = list(records)
    t = search_totals(records)
    if not t.turns:
        denials = _denials_section(records, cases)
        return ["", "## Words for a person to read", *denials] if denials else []
    ideas = t.ideas.total()
    rows = [
        ("Turns with a search / searches", f"{t.turns} / {t.searches}"),
        ("Searches with no idea to go by (today's search answered)", _of(t.without_ideas, t.searches)),
        ("Ideas dropped because the reader refuses what they are", str(t.ideas_refused)),
        ("Ideas: close / stretch", f"{t.ideas['close']} / {t.ideas['stretch']}"),
        ("Ideas beyond the profile, by the search's own count", _of(t.beyond_profile, ideas)),
        ("Web: ideas it was asked for", _of(t.web_asked, ideas)),
        ("Web: ideas it named a book for", _of(t.web_named, t.web_asked)),
        ("Web: titles named / titles looked up, of every source's", f"{t.titles_named} / {t.looked_up}"),
        (
            "Outside our catalog: ideas with a find that may be offered (new to our catalog / known)",
            f"{_of(t.kept.total(), t.web_asked)} ({t.kept['new']} / {t.kept['known']})",
        ),
        (
            "Outside our catalog: such finds that the answer does not name and the Critic did not leave out (should be 0)",
            str(t.untold),
        ),
        ("Outside our catalog: new books that came without a genre", str(t.without_genres)),
        ("Outside our catalog: why the other finds fell", _listed(t.dropped)),
        (
            "Books handed to the Librarian: to present / in reserve",
            f"{t.handed['presented']} / {t.handed['in_reserve']}",
        ),
        (
            "Books found only outside our catalog: handed over / shown to a reader",
            f"{t.handed['from_web_alone']} / {t.shown_from_web}",
        ),
        ("Refusals the Librarian passed on", str(t.passed_on)),
        ("Refusals the Analyst dropped and code put back", str(t.put_back)),
        ("Things both asked for and refused", str(t.unsettled)),
        (
            "A wish named a refusal, once a turn: held for the whole reply / Librarian asked / given up at once",
            f"{t.collisions_held} / {t.collisions_asked} / {t.collisions_given_up}",
        ),
        ("Parts that were late", _listed(t.late)),
        ("Parts that failed", _listed(t.failed)),
        ("Answers of helpers that could not be used", _listed(t.unusable)),
    ]
    if t.refused_searches:
        rows.append(("Calls past the most a turn may have", str(t.refused_searches)))
    if t.unrecorded:
        rows.append(("Searches that left no record (missing in every number here)", str(t.unrecorded)))
    if t.left_out_beyond:
        rows.append(
            (
                "Searches whose Critic left out more finds than were kept and not named (read them)",
                str(t.left_out_beyond),
            )
        )
    if t.assumed:
        rows.append(("Helper calls charged at an assumed cost, because no usage row told it", str(t.assumed)))
    lines = [
        "",
        "## What the searches for books did",
        "",
        "Counts of what happened over all cases and repeats. None of them is better or worse by itself.",
        "",
        "| | |",
        "|---|---|",
        *(f"| {name} | {value} |" for name, value in rows),
        "",
        "| Seconds per part of a search | Median | Longest | How many |",
        "|---|---|---|---|",
    ]
    if t.look_ups:
        t.seconds["one_look_up"] = t.look_ups
    known = [part for part in _PARTS if t.seconds.get(part)]
    for part in [*known, *sorted(set(t.seconds) - set(_PARTS))]:
        taken = t.seconds[part]
        lines.append(
            f"| {_PART_NAMES.get(part, part)} | {statistics.median(taken):.1f} | {max(taken):.1f} | {len(taken)} |"
        )
    lines += _critic_section(t.critic) + _scouts_section(t.scouts)
    if to_read := _pages_to_read(records, cases):
        lines += [
            "",
            "Shown books whose web pages (or, with the finding scouts, Hardcover's description or Open Library's"
            " subjects) may tell of what the reader refuses. Read each one, the words may deny it:",
            "",
            *to_read,
        ]
    return lines + _denials_section(records, cases)


_NOT_BETTER = "None of these is better or worse by itself."


def _seconds(taken: list[float]) -> str:
    return f"{statistics.median(taken):.1f} / {max(taken):.1f}" if taken else "none"


def _critic_section(c: CriticTotals) -> list[str]:
    """The Critic's step (ADR-130): what it judged, left out, sent back unchecked, moved, and how long it took."""
    if not c.searches:
        return []
    reasons = Counter({_REASON_NAMES.get(why, why): n for why, n in c.left_out.items()})
    rows = [
        ("Searches it was asked about / gave a judgement for", f"{c.searches} / {c.judged}"),
        ("Searches in which it was late / failed", f"{c.late} / {c.failed}"),
        ("Books it was given / kept as judged / came back unchecked", f"{c.books} / {c.kept} / {c.unchecked}"),
        ("Books left out, by reason", _listed(reasons)),
        (
            "Of those: found outside our catalog alone / found outside at all / of the stretch",
            f"{c.web_left_out} / {c.finds_left_out} / {c.stretch_left_out}",
        ),
        ("Books that came back unchecked, by why", _listed(c.unchecked_why)),
        ("Reasons it gave that did not count", str(c.overruled)),
        ("Answers that wanted every book out", str(c.threw_out_all)),
        (
            "Answers whose order within an idea differed from code's (books moved)",
            f"{c.moved_searches} ({c.moved_books})",
        ),
        ("Its seconds: median / longest", _seconds(c.seconds)),
        (
            "Searches in which the reader's ratings / unlinked series could not be read",
            f"{c.taste_unread} / {c.series_unread}",
        ),
    ]
    return [
        "",
        "### The Critic's step",
        "",
        f"{_NOT_BETTER} More books left out can be a sharper Critic or a cautious one; read the conversations. A"
        " book it left out is no book the search lost: it is not counted among the finds the answer does not name.",
        "",
        "| | |",
        "|---|---|",
        *(f"| {name} | {value} |" for name, value in rows),
    ]


def _scouts_section(s: ScoutTotals) -> list[str]:
    """The finding scouts (ADR-131): who was asked, named, kept, was late or failed, and Hardcover's requests."""
    if not s.searches:
        return []
    lines = [
        "",
        "### The finding scouts",
        "",
        f"{_NOT_BETTER} Hardcover and Open Library charge nothing; their requests are counted here.",
        "",
        "| Source | Ideas it was asked for | Ideas it named a book for | Late | Failed | Not asked |",
        "|---|---|---|---|---|---|",
    ]
    for source in _SOURCES:
        not_asked = s.problems[(source, "not_asked")] + sum(n for (where, _), n in s.why_not.items() if where == source)
        lines.append(
            f"| {_SOURCE_NAMES[source]} | {s.asked[source]} | {s.ideas_named[source]} |"
            f" {s.problems[(source, 'late')]} | {s.problems[(source, 'failed')]} | {not_asked} |"
        )
    hardcover = {role: s.hardcover.get(role, dict.fromkeys(_OUTCOMES, 0)) for role in _ROLES}
    why = Counter(
        {f"{_SOURCE_NAMES[where]}: {reason.replace('_', ' ')}": n for (where, reason), n in s.why_not.items()}
    )
    by_source = " / ".join(str(s.kept_from[source]) for source in _SOURCES)
    rows = [
        ("Not asked by design, and why", _listed(why)),
        (
            "Not asked for want of a source's share of its limit",
            str(sum(s.problems[(x, "not_asked")] for x in _SOURCES)),
        ),
        ("Books named: the web / Hardcover / Open Library", " / ".join(str(s.books_named[x]) for x in _SOURCES)),
        (
            "Books on the merged lists / named by two sources / not looked up",
            f"{s.merged} / {s.named_by_two} / {s.not_looked_up}",
        ),
        ("Kept finds that a source had named: the web / Hardcover / Open Library", by_source),
        ("Kept finds that two sources had named", str(s.kept_by_two)),
        (
            "Books handed over found outside, by each source that named them (a book two named counts twice): the web"
            " / Hardcover / Open Library",
            " / ".join(str(s.shown_from[x]) for x in _SOURCES),
        ),
        (
            "Search words: the Analyst's / the fixed rule's / none",
            f"{s.words['analyst']} / {s.words['rules']} / {s.words['none']}",
        ),
        (
            "Ideas of a request for new books / for which Hardcover had no new release of the kind",
            f"{s.new_release_ideas} / {s.none_matched}",
        ),
        (
            "Hardcover's requests: by the scouts (refused with a 429, failed)",
            f"{hardcover['scouts']['sent']} ({hardcover['scouts']['refused']}, {hardcover['scouts']['failed']})",
        ),
        (
            "Hardcover's requests: by the look-ups (refused with a 429, failed)",
            f"{hardcover['look_ups']['sent']} ({hardcover['look_ups']['refused']}, {hardcover['look_ups']['failed']})",
        ),
        ("Open Library's requests", str(s.open_library_requests)),
        *((f"{_SOURCE_NAMES[x]}'s seconds: median / longest", _seconds(s.seconds[x])) for x in _SOURCES),
    ]
    return [*lines, "", "| | |", "|---|---|", *(f"| {name} | {value} |" for name, value in rows)]


__all__ = ["CriticTotals", "ScoutTotals", "SearchTotals", "ideas_markdown", "search_totals"]
