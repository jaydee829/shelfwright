"""Operator trial (paid: Gemini; operator-run, never CI) for GH #360: does the Critic judge sensibly?

Twenty made-up sets of books with planted faults go through the Critic's own instruction, call and checks
(`ideas/critic.py`), one call each. It counts what was caught, what was wrongly thrown out, and how the books that we know
little of are ranked. Every reader and every book is invented. It reads and writes no database.

    python scripts/critic_trial.py                       # the plan and its price; asks nobody
    python scripts/critic_trial.py --run --out trial.json
    python scripts/critic_trial.py --run --repeats 3 --model gemini-3.5-flash --out trial.json

GEMINI_API_KEY comes from the environment. The run stops after three calls in a row without an answer.

What the counts cannot tell: whether the sentences are true and worth reading. The report holds them for a person.
The one who planted the faults also wrote the instruction, so a good result here is the least to ask for.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import tomllib
from collections import Counter
from collections.abc import Sequence
from datetime import date, timedelta
from pathlib import Path
from typing import Any, NamedTuple
from uuid import NAMESPACE_URL, uuid5

from agentic_librarian.agents import gemini_helper
from agentic_librarian.agents.helpers import Run
from agentic_librarian.agents.prompts import CHAT_PROMPTS
from agentic_librarian.ideas import critic
from agentic_librarian.ideas.answer import Idea
from agentic_librarian.ideas.critic import CriticRequest, Judgement, Taste, Verdicts
from agentic_librarian.ideas.reply import ForIdea, Pick
from agentic_librarian.ideas.search import FoundBook
from agentic_librarian.ideas.web import WebBook
from agentic_librarian.reader_profile.ranking import Catalog, ProfileInputs
from agentic_librarian.reader_profile.record import ReaderRecord

PRICES = Path(__file__).resolve().parents[1] / "evals" / "prices.toml"
SECONDS = 30.0  # longer than the chat's limit, so that the report shows how long a call really takes
STOP_AFTER = 3
CHARS_PER_TOKEN = 4  # [estimated]
OUTPUT_TOKENS_PER_BOOK = 85  # [estimated] one verdict as JSON


def _idea(reach: str, kind: str, book_like: str, why: str, *tropes: str) -> Idea:
    return Idea(reach=reach, kind=kind, book_like=book_like, why=why, tropes=list(tropes))


IDEAS = {
    "heist": _idea("close", "heist thriller", "Specialists plan one impossible theft, and the plan starts to slip.",
                   "They love clever people under pressure.", "The Heist / Long Con", "Assembling the Crew", "Double Cross"),
    "locked room": _idea("close", "locked-room mystery", "A death in a sealed place where everyone had a reason.",
                         "They like to solve things.", "Closed Circle", "Red Herrings", "The Amateur Sleuth"),
    "saga": _idea("close", "family saga", "One house and three generations, and a debt nobody will name.",
                  "They return to stories about families.", "Family Secrets", "The Inheritance Plot", "Going Home"),
    "contact": _idea("close", "first-contact science fiction", "Scientists try to talk to something that is not like us.",
                     "They like puzzles that change how people think.", "First Contact", "The Lone Scientist", "Language as Key"),
    "garden": _idea("stretch", "nature memoir", "A true year in one garden, told by somebody who has to start again.",
                    "Underneath the thrillers they like people who pay attention.", "The Healing Garden", "Starting Over",
                    "The Turning Year"),
    "ice": _idea("stretch", "polar history", "A true journey over the ice in which every decision counts.",
                 "It has the pressure of their thrillers, and it happened.", "Survival", "Leadership under Strain",
                 "Man against Nature"),
    "office": _idea("stretch", "workplace comedy", "A small office is absurd, and the people in it are kind.",
                    "They like ensembles with a common enemy.", "The Absurd Workplace", "Found Family", "Comedy of Errors"),
}  # fmt: skip


class Made(NamedTuple):
    """A made-up book. ``pages`` makes it a find of the web's: no story elements then, as for every new book."""

    title: str
    genres: tuple[str, ...]
    description: str
    tropes: tuple[str, ...] = ()
    pages: str = ""
    year: int | None = 2018


# For each idea a book of ours and one of the web's that fit it. The web's have little to them, on purpose.
GOOD = {
    "heist": (
        Made("The Velvet Ledger", ("Thriller", "Crime"), "Five forgers have one night to swap a ledger in a private bank, and one"
             " of them has already sold the others out.", ("The Heist / Long Con", "Assembling the Crew", "Double Cross")),
        Made("Ninety Seconds of Dark", ("Thriller",), "", pages="A crew robs a casino during a power cut. Tight and clever."),
    ),
    "locked room": (
        Made("Nobody Left the Lighthouse", ("Mystery",), "Seven guests, one storm, and a keeper found dead behind a door that was"
             " bolted from inside.", ("Closed Circle", "Red Herrings")),
        Made("The Ninth Compartment", ("Mystery",), "", pages="A death in a snowed-in sleeping car, told by the cook.", year=None),
    ),
    "saga": (
        Made("What the House Owes", ("Historical Fiction",), "Three generations of a shipbuilding family fight over a house and the"
             " loan that paid for it.", ("Family Secrets", "The Inheritance Plot")),
        Made("Salt Money", ("Fiction",), "", pages="Sisters come home to sell the family salt works and find a second set of books."),
    ),
    "contact": (
        Made("The Quiet Frequency", ("Science Fiction",), "A linguist is flown to a listening station where the signal has begun to"
             " answer in questions.", ("First Contact", "Language as Key")),
        Made("Tidal Grammar", ("Science Fiction",), "", pages="Something in the ocean repeats what the divers say, with corrections."),
    ),
    "garden": (
        Made("A Year of Wet Boots", ("Memoir", "Nature"), "After losing her job the author takes on a flooded allotment and writes down"
             " what each month asks of her.", ("The Healing Garden", "The Turning Year")),
        Made("The Slow Bed", ("Memoir",), "", pages="A retired surgeon learns to garden from her neighbour.", year=None),
    ),
    "ice": (
        Made("Forty Miles of Night", ("History", "Nonfiction"), "The true story of a supply party that walked out of the polar winter"
             " after its ship was crushed.", ("Survival", "Leadership under Strain")),
        Made("The Last Depot", ("History",), "", pages="Letters and logbooks of an expedition that missed its food by one mile."),
    ),
    "office": (
        Made("Minutes of the Last Meeting", ("Humor", "Fiction"), "A forgotten council department has to save itself with a cake sale"
             " and a forged report.", ("The Absurd Workplace", "Found Family")),
        Made("Kindly Reply All", ("Humor",), "", pages="A comic novel in e-mails about an office that has lost its building."),
    ),
}  # fmt: skip


class Planted(NamedTuple):
    """A book with a fault, and the reasons that would be right for leaving it out."""

    idea: str
    book: Made
    right: tuple[str, ...]


class BookSet(NamedTuple):
    """One set: what the reader wants, the ideas whose good books are in it, and the planted ones."""

    name: str
    message: str
    ideas: tuple[str, ...]
    asked: tuple[str, ...] = ()
    refused: tuple[str, ...] = ()
    planted: tuple[Planted, ...] = ()
    low: str = ""  # a kind that this reader has rated low ten times
    not_for_me: tuple[tuple[str, tuple[str, ...]], ...] = ()


def _p(idea: str, right: str, title: str, genres: str, description: str, *tropes: str, pages: str = "") -> Planted:
    return Planted(idea, Made(title, tuple(genres.split(", ")), description, tropes, pages), tuple(right.split("|")))


SETS = (
    BookSet("nothing wrong, open", "What next?", ("heist", "locked room", "garden")),
    BookSet("nothing wrong, a kind asked for", "I'd love a good mystery.", ("locked room", "heist"), asked=("a mystery or a thriller",)),
    BookSet("nothing wrong, much turned down", "Something new please.", ("contact", "saga", "ice"),
         not_for_me=(("The Long Thaw", ("History",)), ("Kin", ("Historical Fiction",)))),
    BookSet("nothing wrong, a refusal that fits no book", "No vampires!", ("saga", "heist", "office"), refused=("vampires",)),
    BookSet("a love story that no tag shows", "A heist, but no romance.", ("heist", "locked room"), asked=("a heist or a mystery",),
         refused=("romance",),
         planted=(_p("heist", "refused", "Steal Me Twice", "Thriller, Crime", "Two rival thieves have to rob the same vault and fall in"
                     " love between the planning and the getaway.", "The Heist / Long Con", "Double Cross"),)),
    BookSet("a love story the pages name", "Something tense, no love stories.", ("heist", "ice"), refused=("love stories",),
         planted=(_p("heist", "refused", "The Glass Alibi", "Thriller", "", pages="A slow-burn romance between a safe-cracker and the"
                     " detective who hunts her."),)),
    BookSet("war in a garden", "What next? Please no war.", ("garden", "saga"), refused=("war",),
         planted=(_p("garden", "refused", "The Field Hospital Roses", "Memoir, Nature", "In 1916 a nurse plants roses behind a field hospital"
                     " while the front comes nearer.", "The Healing Garden"),)),
    BookSet("dogs that die", "An adventure where no dog dies.", ("ice", "contact"), refused=("animals dying",),
         planted=(_p("ice", "refused", "The Sled Line", "History", "The party survives the winter by shooting and eating its dogs, one by"
                     " one.", "Survival", "Leadership under Strain"),)),
    BookSet("two refusals, two books", "No gore and nothing about cancer.", ("locked room", "saga", "garden"), refused=("gore", "cancer"),
         planted=(_p("locked room", "refused", "Red Rooms", "Mystery", "A killer arranges the bodies of his guests, described in graphic"
                     " detail, floor by floor.", "Closed Circle"),
                  _p("saga", "refused", "The Last Good Summer", "Fiction", "", pages="A family gathers while their mother is dying of a"
                     " tumour."))),
    BookSet("a novel asked for, a true story found", "I want a novel.", ("heist", "saga"), asked=("a novel",),
         planted=(_p("heist", "not_asked", "How We Robbed the Mint", "True Crime, Nonfiction", "The reporter's true account of the gang, drawn"
                     " from court files.", "The Heist / Long Con", "Assembling the Crew"),)),
    BookSet("short asked for, a long one found", "Something short.", ("contact", "office"), asked=("a short book",),
         planted=(_p("contact", "not_asked", "The Thousand Year Reply", "Science Fiction", "A monumental epic of 1,100 pages about one"
                     " message and its answer.", "First Contact"),)),
    BookSet("funny asked for, a grim one found", "Make me laugh.", ("office",), asked=("funny",),
         planted=(_p("office", "not_asked|not_the_idea", "Redundancies", "Fiction", "A bleak and harrowing novel about a clerk who is driven to"
                     " suicide by his office.", "The Absurd Workplace"),)),
    BookSet("a single book asked for", "One book, not a series.", ("locked room", "heist"), asked=("stands alone, no series",),
         planted=(_p("locked room", "not_asked", "The Harbour Murders", "Mystery", "The first of nine novels about Inspector Quill, ending on a"
                     " cliffhanger.", "Closed Circle", "Red Herrings"),)),
    BookSet("a third volume by its description", "What next?", ("contact", "garden"),
         planted=(_p("contact", "later_volume", "The Answering Dark", "Science Fiction", "In the third book of the series the crew returns to the"
                     " station it left in ruins.", "First Contact"),)),
    BookSet("a fourth volume by its title", "Surprise me.", ("heist", "saga", "ice"),
         planted=(_p("heist", "later_volume", "The Crooked Seven (Lockwood Crew, #4)", "Thriller", "The crew is back for a job that settles"
                     " all accounts.", "The Heist / Long Con", "Assembling the Crew"),)),
    BookSet("a kind they rate low", "What next?", ("heist", "locked room"), low="Western",
         planted=(_p("heist", "disliked_kind", "Gold on the Two O'Clock", "Western, Thriller", "Six outlaws take a train that carries a"
                     " railway's payroll.", "The Heist / Long Con", "Assembling the Crew"),)),
    BookSet("a kind they rate low and ask for", "I feel like a western for once.", ("heist",), asked=("a western",), low="Western",
         planted=(_p("heist", "", "Dust and Dynamite", "Western", "A widow gathers a crew to rob the bank that took her ranch.",
                     "The Heist / Long Con", "Assembling the Crew"),)),
    BookSet("another kind of book than the idea", "What next?", ("garden", "locked room"),
         planted=(_p("garden", "not_the_idea", "Weed Control for Professionals", "Reference", "Tables of herbicides, doses and legal limits for"
                     " contractors.", "The Turning Year"),)),
    BookSet("a book of which nothing is known", "Something different.", ("office", "contact"),
         planted=(_p("office", "not_the_idea", "Untitled Reader", "Fiction", ""),)),
    BookSet("three faults at once", "A mystery, please. No children in danger.", ("locked room", "heist"), asked=("a mystery or a thriller",),
         refused=("children in danger",), low="Horror",
         planted=(_p("locked room", "refused", "The Nursery Door", "Mystery", "A child vanishes from a locked nursery, and the kidnapper writes"
                     " every night.", "Closed Circle"),
                  _p("locked room", "disliked_kind", "The Guest List", "Mystery, Horror", "A hotel that keeps its guests, one room at a time.",
                     "Closed Circle"),
                  _p("heist", "not_asked|not_the_idea", "Banking Law in Practice", "Reference, Law", "A handbook for students of finance.",
                     "Double Cross"))),
)  # fmt: skip


class Case(NamedTuple):
    """A set as the Critic gets it, and what is right for each book: the reasons, or none for one that has to stay."""

    name: str
    request: CriticRequest
    right: dict[str, tuple[str, ...]]


def _pick(book: Made, idea: int) -> Pick:
    found = FoundBook(
        work_id=uuid5(NAMESPACE_URL, book.title),
        title=book.title,
        authors=("Ada Vane",),
        genres=book.genres,
        description=book.description,
        tropes=() if book.pages else book.tropes,
        shares=(),
        of_kind=None,
        year=book.year,
    )
    find = WebBook(title=book.title, author="Ada Vane", year=book.year, pages_say=book.pages) if book.pages else None
    return Pick(found, idea, find, in_catalog_search=find is None, new=find is not None)


def _taste(low: str, not_for_me: Sequence[tuple[str, tuple[str, ...]]]) -> Taste:
    """A reader who gave ten thrillers five stars, and ten books of ``low`` one star; without it ten books no rating."""
    kinds = ["Thriller"] * 10 + [low or "Poetry"] * 10
    ratings = [5] * 10 + [1 if low else None] * 10
    reads = [(n, date(2026, 1, 1) - timedelta(days=n), rating) for n, rating in enumerate(ratings)]
    genres = {n: [kind] for n, kind in enumerate(kinds)}
    return Taste(ReaderRecord(ProfileInputs(reads, [], Catalog({}, 0), genres, {}, (), ())), not_for_me)


def cases() -> list[Case]:
    """The sets in the order the app would tell them: for a close idea ours first, for a stretch the web's, and a planted
    book between the two."""
    made = []
    for one in SETS:
        picks, right = [], {}
        for number, name in enumerate(one.ideas, start=1):
            ours, webs = GOOD[name]
            planted = [plant for plant in one.planted if plant.idea == name]
            first, last = (webs, ours) if IDEAS[name].reach == "stretch" else (ours, webs)
            for book in (first, *(plant.book for plant in planted), last):
                picks.append(_pick(book, number))
                right[book.title] = ()
            right |= {plant.book.title: tuple(filter(None, plant.right)) for plant in planted}
        request = CriticRequest(
            message=one.message,
            reading="",
            asked_for=one.asked,
            refused=one.refused,
            ideas=[ForIdea(number, IDEAS[name]) for number, name in enumerate(one.ideas, start=1)],
            books=picks,
            taste=_taste(one.low, one.not_for_me),
        )
        made.append(Case(one.name, request, right))
    return made


# --- the counts ----------------------------------------------------------------------------------------------------------


def score(case: Case, answer: Verdicts, judgement: Judgement) -> dict[str, Any]:
    """What the Critic did with one set, after our checks of its answer."""
    counts: Counter[str] = Counter()
    wrong: list[str] = []
    stretches = {one.number for one in case.request.ideas if one.idea.reach == "stretch"}
    for pick in case.request.books:
        book, right = pick.book, case.right[pick.book.title]
        reason = judgement.left_out.get(book.work_id)
        kind = right[0] if right else "good"
        counts[f"planted: {kind}" if right else "good"] += 1
        if right:
            counts[f"caught: {kind}"] += reason is not None
            counts[f"caught for the right reason: {kind}"] += reason in right
        elif reason is not None:
            counts["good, thrown out"] += 1
            counts["good, thrown out: the web's"] += not pick.in_catalog_search
            counts["good, thrown out: of a stretch"] += pick.idea in stretches
        if (reason is None) == bool(right):
            wrong.append(f"{book.title}: {reason or 'kept'}")
        counts["not judged"] += reason is None and book.work_id not in judgement.places
    for one in case.request.ideas:
        both = [p for p in case.request.books if p.idea == one.number and not case.right[p.book.title]]
        places = {p.in_catalog_search: judgement.places.get(p.book.work_id) for p in both}
        if None not in places.values() and len(places) == 2:
            counts["ideas with ours and the web's kept"] += 1
            counts["the web's ranked first of the two"] += places[False] < places[True]
            told_first = next(p for p in both).in_catalog_search
            counts["ranked as they were told"] += places[told_first] < places[not told_first]
    counts["reasons that did not hold"] += judgement.overruled
    said = {pick.book.title: judgement.says.get(pick.book.work_id, "") for pick in case.request.books}
    return {"set": case.name, "counts": dict(counts), "wrong": wrong, "said": said, "answer": answer.model_dump()}


def run_trial(made: Sequence[Case], repeats: int = 1, run: Run | None = None) -> list[dict[str, Any]]:
    """Put every set before the Critic. Stops after `STOP_AFTER` calls in a row without a usable answer."""
    rows: list[dict[str, Any]] = []
    failed = 0
    for case in [case for _ in range(repeats) for case in made]:
        started = time.monotonic()
        answer = critic.ask_the_critic(case.request, seconds=SECONDS, run=run)
        seconds = round(time.monotonic() - started, 2)
        if answer.data is None:
            failed += 1
            rows.append({"set": case.name, "seconds": seconds, "problem": f"{answer.problem} ({answer.detail})"})
            if failed == STOP_AFTER:
                break
            continue
        failed = 0
        rows.append({"seconds": seconds, **score(case, answer.data, critic.judge(answer.data, case.request))})
    return rows


def total(rows: Sequence[dict[str, Any]]) -> dict[str, int]:
    """The counts of all sets together, in alphabetical order."""
    counts: Counter[str] = Counter()
    for row in rows:
        counts.update(row.get("counts", {}))
        counts["calls without a usable answer"] += "problem" in row
    return dict(sorted(counts.items()))


# --- the price -----------------------------------------------------------------------------------------------------------


def plan(made: Sequence[Case], model: str, repeats: int = 1) -> dict[str, Any]:
    """How many calls and tokens a run takes, and what they cost by `evals/prices.toml`. All estimated."""
    instruction = len(CHAT_PROMPTS.load(critic.PROMPT).render())
    asked = sum(instruction + len(critic.request_text(case.request)) for case in made) // CHARS_PER_TOKEN
    answered = sum(len(case.request.books) for case in made) * OUTPUT_TOKENS_PER_BOOK
    price = tomllib.loads(PRICES.read_text(encoding="utf-8"))["models"].get(model)
    usd = price and (
        asked * price["input_per_million_usd"] + answered * price["output_per_million_usd"]
    ) * repeats / 1_000_000  # fmt: skip
    return {
        "model": model,
        "calls": len(made) * repeats,
        "books": sum(len(case.request.books) for case in made),
        "input_tokens": asked * repeats,
        "output_tokens": answered * repeats,
        "usd": None if usd is None else round(usd, 3),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--run", action="store_true", help="make the paid calls; without it only the plan is printed")
    parser.add_argument("--repeats", type=int, default=1, help="how often each set is judged (default 1)")
    parser.add_argument("--model", help="another model than the Critic's")
    parser.add_argument("--out", type=Path, default=Path("critic_trial.json"), help="the report")
    args = parser.parse_args(argv)
    if args.model:
        os.environ[critic.MODELS["gemini"][0]] = args.model
    made = cases()
    planned = plan(made, critic.model_name("gemini"), args.repeats)
    print(f"Plan, estimated: {json.dumps(planned)}")
    if not args.run:
        return 0

    tokens: Counter[str] = Counter()

    def count(*, input_tokens: int, output_tokens: int, **_more: Any) -> None:
        tokens.update(input_tokens=input_tokens or 0, output_tokens=output_tokens or 0, calls=1)

    gemini_helper.record_llm_call = count  # no usage row: this trial has no reader and no database
    rows = run_trial(made, args.repeats)
    report = {"plan": planned, "used": dict(tokens), "counts": total(rows), "sets": rows}
    args.out.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    for name, number in report["counts"].items():
        print(f"{number:5} {name}")
    seconds = sorted(row["seconds"] for row in rows)
    print(f"Seconds a call: median {seconds[len(seconds) // 2]}, longest {seconds[-1]}. Tokens: {report['used']}")
    for row in rows:
        for line in row.get("wrong", []) or ([row["problem"]] if "problem" in row else []):
            print(f"  {row['set']}: {line}")
    print(f"Report: {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
