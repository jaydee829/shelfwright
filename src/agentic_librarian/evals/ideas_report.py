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

from agentic_librarian.evals.cases import Case
from agentic_librarian.evals.constants import REAL_READERS
from agentic_librarian.evals.idea_searches import IdeaSearch, denies, idea_searches, says
from agentic_librarian.evals.records import CaseRecord, StepRecord

# The parts of a search in the order they run (ideas/cycle.py). "whole" is the search from call to answer.
_PARTS = ("prepare", "analyst", "catalog", "web", "look_up", "one_look_up", "search", "whole")
_PART_NAMES = {
    "prepare": "Names of the catalog and reading profile",
    "analyst": "Three ideas",
    "catalog": "Our catalog",
    "web": "The web (slowest of the three)",
    "look_up": "Looking up what the web named (slowest of the three)",
    "one_look_up": "One look-up",
    "search": "Catalog, web and look-ups together",
    "whole": "The whole search",
}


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
        untold: Of those, how many do not stand in the answer as the web's. The app promises every one of them (ADR-124).
        look_ups: The seconds of each look-up.
        without_genres: New books that the sources gave no genre for, a sign that a source had refused us.
        dropped: Finds that fell, by reason.
        put_back: Refusals that the Analyst had dropped and code put back.
        unsettled: Things that were both asked for and refused, which the Librarian was told of.
        passed_on: Refusals the Librarian passed on.
        handed: Books handed over to present, in reserve, and from the web alone.
        shown_from_web: Presented books that only the web had found.
        late: Parts that did not answer in time.
        failed: Parts that broke off.
        seconds: Each part's seconds, one value a search.
        unusable: Helpers' answers that could not be used, by helper and problem.
        assumed: Helper calls whose cost is an assumption, because no usage row told it.
        unrecorded: Searches that left no record on their span.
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
    look_ups: list[float] = field(default_factory=list)
    without_genres: int = 0
    dropped: Counter[str] = field(default_factory=Counter)
    put_back: int = 0
    unsettled: int = 0
    passed_on: int = 0
    handed: Counter[str] = field(default_factory=Counter)
    shown_from_web: int = 0
    late: Counter[str] = field(default_factory=Counter)
    failed: Counter[str] = field(default_factory=Counter)
    seconds: dict[str, list[float]] = field(default_factory=lambda: defaultdict(list))
    unusable: Counter[str] = field(default_factory=Counter)
    assumed: int = 0
    unrecorded: int = 0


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
    told = sum("the web" in str(row.get("from")) for row in search.books)
    totals.untold += max(sum(bool(idea.get("kept")) for idea in ideas) - told, 0)
    asked = did.get("request") or {}
    totals.put_back += int(asked.get("refusals_put_back") or 0)
    totals.unsettled += int(asked.get("unsettled") or 0)
    totals.ideas_refused += int(asked.get("ideas_refused") or 0)
    books = did.get("books") or {}
    totals.handed.update({name: int(books.get(name) or 0) for name in ("presented", "in_reserve", "from_web_alone")})
    totals.late.update(_part(str(name)) for name in did.get("late") or ())
    totals.failed.update(_part(str(name)) for name in did.get("failed") or ())
    for part, seconds in (did.get("seconds") or {}).items():
        totals.seconds[str(part)].append(float(seconds))


def _shown_from_web(step: StepRecord, searches: list[IdeaSearch]) -> int:
    web_alone = {str(row.get("work_id")) for search in searches for row in search.books if row.get("from") == "the web"}
    return sum(pick.work_id in web_alone for pick in step.picks)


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
        ("Web: titles named / looked up", f"{t.titles_named} / {t.looked_up}"),
        (
            "Web: ideas with a book that may be offered (new to our catalog / known)",
            f"{_of(t.kept.total(), t.web_asked)} ({t.kept['new']} / {t.kept['known']})",
        ),
        ("Web: such books that the answer does not name (should be 0)", str(t.untold)),
        ("Web: new books that came without a genre", str(t.without_genres)),
        ("Web: why the others fell", _listed(t.dropped)),
        (
            "Books handed to the Librarian: to present / in reserve",
            f"{t.handed['presented']} / {t.handed['in_reserve']}",
        ),
        (
            "Books that only the web found: handed over / shown to a reader",
            f"{t.handed['from_web_alone']} / {t.shown_from_web}",
        ),
        ("Refusals the Librarian passed on", str(t.passed_on)),
        ("Refusals the Analyst dropped and code put back", str(t.put_back)),
        ("Things both asked for and refused", str(t.unsettled)),
        ("Parts that were late", _listed(t.late)),
        ("Parts that failed", _listed(t.failed)),
        ("Answers of helpers that could not be used", _listed(t.unusable)),
    ]
    if t.refused_searches:
        rows.append(("Calls past the most a turn may have", str(t.refused_searches)))
    if t.unrecorded:
        rows.append(("Searches that left no record (missing in every number here)", str(t.unrecorded)))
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
    if to_read := _pages_to_read(records, cases):
        lines += [
            "",
            "Shown books whose web pages may tell of what the reader refuses. Read each one, the words may deny it:",
            "",
            *to_read,
        ]
    return lines + _denials_section(records, cases)


__all__ = ["SearchTotals", "ideas_markdown", "search_totals"]
