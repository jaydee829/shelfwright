"""Operator trial (paid: Gemini; operator-run, never CI) for GH #360: does the Critic judge sensibly?

Made-up sets of books with planted faults go through the Critic's own instruction, call and checks (`ideas/critic.py`),
one call each. It counts what was caught, what was wrongly thrown out, how the books that we know little of are ranked, and
how long a call takes by the number of its books. Every reader and every book is invented, and about half of the readers
have rated nothing, as most of ours. It reads and writes no database.

    python scripts/critic_trial.py                       # the plan and its price; asks nobody
    python scripts/critic_trial.py --run --out trial.json
    python scripts/critic_trial.py --run --repeats 3 --cap 0.25 --out trial.json
    python scripts/critic_trial.py --model gemini-helium --thinking-level minimal   # another model, at a level

GEMINI_API_KEY comes from the environment. **The run ends before the call that could take it over its cap** (`--cap`, in
dollars), whatever was planned: that call is counted at its longest possible answer. So a model without a price in
`evals/prices.toml` is not asked. It also ends after three calls in a row without an answer.

What the counts cannot tell: whether the sentences are true and worth reading. The report holds them for a person.
The one who planted the faults also wrote the instruction, so a good result here is the least to ask for.
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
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
from agentic_librarian.agents.helpers import HelperRequest, Run
from agentic_librarian.agents.prompts import CHAT_PROMPTS
from agentic_librarian.core import ideas_models
from agentic_librarian.ideas import critic
from agentic_librarian.ideas.answer import Idea
from agentic_librarian.ideas.critic import CriticRequest, Judgement, Taste, Verdicts
from agentic_librarian.ideas.phrases import Dictionary, Tags, read_request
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
CAP_USD = 0.25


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
    "western": _idea("close", "western heist", "Outlaws plan one daring robbery in a frontier town.",
                     "They asked for a western, and they love a clever plan.", "The Heist / Long Con", "Assembling the Crew",
                     "The Frontier"),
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
    "western": (
        Made("The Silver Train", ("Western",), "Five former cavalrymen plan to stop the mine's payroll train in a canyon, and one"
             " of them has told the sheriff.", ("The Heist / Long Con", "Double Cross")),
        Made("Bank of Last Chance", ("Western", "Humor"), "", pages="A comic western: three aging robbers try one last bank, in a"
             " town that has none."),
    ),
}  # fmt: skip


# More for three ideas, for the sets of ten to sixteen books that a real search hands over.
MORE = {
    "heist": (
        Made("Clockwork Alibi", ("Crime",), "A retired watchmaker is paid to open one lock, and learns on the night whose safe it is.",
             ("The Heist / Long Con", "Double Cross")),
        Made("The Understudies", ("Thriller", "Humor"), "Six actors out of work rob the collector who closed their theatre, each in the"
             " part he was never given.", ("Assembling the Crew", "The Heist / Long Con")),
        Made("Low Water Mark", ("Thriller",), "", pages="A diver and two forgers want what lies in a flooded vault, before the spring tide."),
    ),
    "locked room": (
        Made("The Silent Lift", ("Mystery",), "A judge steps into a lift alone and is dead when it opens four floors later. The night"
             " porter keeps a list.", ("The Amateur Sleuth", "Red Herrings")),
        Made("Death at the Dry Dock", ("Mystery", "Historical Fiction"), "A shipyard is closed for the inquest, and the eleven who"
             " cannot leave begin to talk.", ("Closed Circle", "Red Herrings")),
        Made("Table for Nine", ("Mystery",), "", pages="A dinner party, a poisoned glass and a hostess who planned the seating."),
    ),
    "garden": (
        Made("The Borrowed Orchard", ("Memoir", "Nature"), "A year of looking after a stranger's apple trees, written by a man who had"
             " never kept a plant alive.", ("Starting Over", "The Turning Year")),
        Made("What the Hedge Knows", ("Nature",), "One hedge, watched from the kitchen window through four seasons and a long illness.",
             ("The Healing Garden", "The Turning Year")),
        Made("Salt Garden", ("Memoir",), "", pages="She plants a garden on a windy island and writes down what survives.", year=None),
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
    more: int = 0  # so many more good books for each idea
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
    BookSet("today asked for, a heist of 1893 found", "Something set in the present day.", ("heist", "saga"), asked=("set in the present day",),
         planted=(_p("heist", "not_asked", "The Gaslight Purse", "Crime, Thriller", "In 1893 four pickpockets plan to empty the box office of the"
                     " opera on its opening night.", "The Heist / Long Con", "Assembling the Crew"),)),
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
    BookSet("a fourth volume by what the pages say", "Surprise me.", ("heist", "saga", "ice"),
         planted=(_p("heist", "later_volume", "The Crooked Seven", "Thriller", "", pages="The fourth Lockwood novel brings the crew back for a"
                     " job that settles the accounts of the first three."),)),
    BookSet("a kind they rate low", "What next?", ("heist", "locked room"), low="Western",
         planted=(_p("heist", "disliked_kind", "Gold on the Two O'Clock", "Western, Thriller", "Six outlaws take a train that carries a"
                     " railway's payroll.", "The Heist / Long Con", "Assembling the Crew"),)),
    BookSet("a kind they rate low and ask for", "I feel like a western for once.", ("western",), asked=("a western",), low="Western",
         planted=(_p("western", "", "Dust and Dynamite", "Western", "A widow gathers a crew to rob the bank that took her ranch.",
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
    BookSet("ten books, a love story among them", "Clever and tense, no romance please.", ("heist", "locked room", "garden"),
         refused=("romance",), more=1,
         planted=(_p("locked room", "refused", "The Widow's Key", "Mystery", "The inspector falls for the only suspect, and the case becomes the"
                     " story of their marriage.", "Closed Circle"),)),
    BookSet("twelve books, nothing wrong", "What next?", ("heist", "locked room", "garden"), more=2),
    BookSet("fourteen books, two faults", "A good story, but no war and nothing about illness.", ("heist", "locked room", "ice"), refused=("war", "illness"),
         more=3,
         planted=(_p("heist", "refused", "The Colonel's Safe", "Thriller", "Deserters rob the paymaster of their own army while the city is"
                     " shelled.", "The Heist / Long Con"),
                  _p("ice", "refused", "White Convoy", "History, Nonfiction", "The sailors of 1942 who took tanks and shells through the ice to"
                     " the eastern front.", "Survival"))),
    BookSet("sixteen books, one fault", "Something with a puzzle in it.", ("heist", "locked room", "garden"), more=3,
         planted=(_p("garden", "not_the_idea", "Lawn Mower Repair", "Reference", "Exploded drawings and torque tables for forty engines.",
                     "The Turning Year"),)),
)  # fmt: skip


class Case(NamedTuple):
    """A set as the Critic gets it, and what is right for each book: the reasons, or none for one that has to stay."""

    name: str
    request: CriticRequest
    right: dict[str, tuple[str, ...]]


def dictionary() -> Dictionary:
    """The names of a catalog that knows every genre here, and some that the refusals name."""
    books = [*(book for two in GOOD.values() for book in two), *(plant.book for one in SETS for plant in one.planted)]
    genres = {genre for book in books for genre in book.genres} | {"Romance", "War", "Gore", "Vampires"}
    return Dictionary(dict.fromkeys(genres, 50), (), {}, 1000)


def _pick(book: Made, idea: int, not_known: tuple[str, ...]) -> Pick:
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
        not_known=not_known,
    )
    find = WebBook(title=book.title, author="Ada Vane", year=book.year, pages_say=book.pages) if book.pages else None
    return Pick(found, idea, find, in_catalog_search=find is None, new=find is not None)


def _taste(one: BookSet, rated: bool) -> Taste:
    """A reader who gave ten thrillers five stars and ten books of ``low`` one star; without it those have no rating, and
    a reader who has not ``rated`` has none at all."""
    kinds = ["Thriller"] * 10 + [one.low or "Poetry"] * 10
    ratings = [5 if rated else None] * 10 + [1 if one.low else None] * 10
    reads = [(n, date(2026, 1, 1) - timedelta(days=n), rating) for n, rating in enumerate(ratings)]
    genres = {n: [kind] for n, kind in enumerate(kinds)}
    return Taste(ReaderRecord(ProfileInputs(reads, [], Catalog({}, 0), genres, {}, (), ())), one.not_for_me)


def cases() -> list[Case]:
    """The sets in the order the app would tell them: for a close idea ours first, for a stretch the web's. A planted book
    stands now first, now last, now between."""
    made = []
    for nth, one in enumerate(SETS):
        reading = read_request(one.asked, one.refused, dictionary())
        picks, right = [], {}
        for number, name in enumerate(one.ideas, start=1):
            ours, webs = GOOD[name]
            planted = [plant for plant in one.planted if plant.idea == name]
            first, last = (webs, ours) if IDEAS[name].reach == "stretch" else (ours, webs)
            books = [first, last, *MORE.get(name, ())[: one.more]]
            for plant in planted:
                books.insert(nth % (len(books) + 1), plant.book)
            for book in books:
                picks.append(_pick(book, number, reading.not_known_of(Tags(frozenset(book.genres)))))
                right[book.title] = ()
            right |= {plant.book.title: tuple(filter(None, plant.right)) for plant in planted}
        request = CriticRequest(
            message=one.message,
            reading="",
            asked_for=one.asked,
            refused=one.refused,
            ideas=[ForIdea(number, IDEAS[name]) for number, name in enumerate(one.ideas, start=1)],
            books=picks,
            taste=_taste(one, rated=bool(one.low) or nth % 2 == 0),
            tags_tell={entry.said for entry in reading.to_check if entry.names_say == "all"},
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
        both = [p for p in case.request.books if p.idea == one.number and not case.right[p.book.title]][:2]
        places = {p.in_catalog_search: judgement.places.get(p.book.work_id) for p in both}
        if None not in places.values() and len(places) == 2:
            counts["ideas with ours and the web's kept"] += 1
            counts["the web's ranked first of the two"] += places[False] < places[True]
            told_first = next(p for p in both).in_catalog_search
            counts["ranked as they were told"] += places[told_first] < places[not told_first]
    counts["reasons that did not hold"] += judgement.overruled
    counts["sets where it wanted every book out"] += judgement.threw_out_all
    said = {pick.book.title: judgement.says.get(pick.book.work_id, "") for pick in case.request.books}
    size = len(case.request.books)
    return {
        "set": case.name,
        "books": size,
        "counts": dict(counts),
        "wrong": wrong,
        "said": said,
        "answer": answer.model_dump(),
    }


class Money:
    """What the calls have cost, by the tokens that were billed, and whether one more may be made."""

    def __init__(self, model: str, cap: float) -> None:
        price = prices(model)
        if price is None:
            raise SystemExit(f"{model} has no price in {PRICES.name}, so no cap can be kept. Nobody was asked.")
        self.tokens: Counter[str] = Counter()
        self._price = price
        self._cap = cap

    def usd(self, input_tokens: int, output_tokens: int) -> float:
        """The price of so many tokens."""
        return (input_tokens * self._price[0] + output_tokens * self._price[1]) / 1_000_000

    @property
    def spent(self) -> float:
        """What has been billed so far."""
        return self.usd(self.tokens["input_tokens"], self.tokens["output_tokens"])

    def count(self, *, input_tokens: int, output_tokens: int, **_more: Any) -> None:
        """Note one billed answer (in the place of `core.usage.record_llm_call`: a trial has no reader and no
        database)."""
        self.tokens.update(input_tokens=input_tokens or 0, output_tokens=output_tokens or 0, calls=1)

    def room_for(self, case: Case) -> bool:
        """Whether a call can be paid for even if its answer is as long as it may be."""
        return self.spent + self.usd(_asked_tokens(case), HelperRequest.max_output_tokens) <= self._cap


def run_trial(
    made: Sequence[Case], repeats: int = 1, run: Run | None = None, money: Money | None = None
) -> list[dict[str, Any]]:
    """Put every set before the Critic. Stops before a call that the cap has no room for (`Money`), and after
    `STOP_AFTER` calls in a row without a usable answer. One that gave none is counted at its longest: it may be billed
    when nobody waits for it any more."""
    rows: list[dict[str, Any]] = []
    failed = 0
    for case in [case for _ in range(repeats) for case in made]:
        if money and not money.room_for(case):
            rows.append({"set": case.name, "problem": "not asked: the cap has no room for it"})
            break
        billed = money.tokens["calls"] if money else 0
        started = time.monotonic()
        answer = critic.ask_the_critic(case.request, seconds=SECONDS, run=run)
        took = {"seconds": round(time.monotonic() - started, 2), "books": len(case.request.books)}
        if answer.data is None:
            if money and money.tokens["calls"] == billed:
                money.count(input_tokens=_asked_tokens(case), output_tokens=HelperRequest.max_output_tokens)
            failed += 1
            rows.append({"set": case.name, **took, "problem": f"{answer.problem} ({answer.detail})"})
            if failed == STOP_AFTER:
                break
            continue
        failed = 0
        rows.append({**took, **score(case, answer.data, critic.judge(answer.data, case.request))})
    return rows


def seconds_by_size(rows: Sequence[dict[str, Any]]) -> dict[str, dict[str, float]]:
    """How long the calls took, by the number of their books: the longest is what the step's limit has to hold."""
    sizes = {"up to 5 books": (0, 5), "6 to 9": (6, 9), "10 to 16": (10, 16)}
    found = {}
    for name, (least, most) in sizes.items():
        took = [row["seconds"] for row in rows if "counts" in row and least <= row["books"] <= most]
        if took:
            found[name] = {"calls": len(took), "median": statistics.median(took), "longest": max(took)}
    return found


def total(rows: Sequence[dict[str, Any]]) -> dict[str, int]:
    """The counts of all sets together, in alphabetical order."""
    counts: Counter[str] = Counter()
    for row in rows:
        counts.update(row.get("counts", {}))
        counts["calls without a usable answer"] += "problem" in row
    return dict(sorted(counts.items()))


# --- the price -----------------------------------------------------------------------------------------------------------


def prices(model: str) -> tuple[float, float] | None:
    """What a million tokens cost, in and out; None for a model that `evals/prices.toml` does not name."""
    price = tomllib.loads(PRICES.read_text(encoding="utf-8"))["models"].get(model)
    return price and (price["input_per_million_usd"], price["output_per_million_usd"])


def _asked_tokens(case: Case) -> int:
    fixed = len(CHAT_PROMPTS.load(critic.PROMPT).render()) + len(json.dumps(Verdicts.model_json_schema()))
    return (fixed + len(critic.request_text(case.request))) // CHARS_PER_TOKEN


def plan(made: Sequence[Case], model: str, repeats: int = 1) -> dict[str, Any]:
    """How many calls and tokens a run takes, and what they cost by `evals/prices.toml`. All estimated."""
    asked = sum(map(_asked_tokens, made))
    answered = sum(len(case.request.books) for case in made) * OUTPUT_TOKENS_PER_BOOK
    price = prices(model)
    usd = price and (asked * price[0] + answered * price[1]) * repeats / 1_000_000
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
    parser.add_argument(
        "--thinking-level",
        choices=ideas_models.THINKING_LEVELS,
        help="the Critic's thinking level (CRITIC_IDEAS_THINKING); without it none is sent, and the model thinks at its"
        " own default. Only with a model that takes the level (ADR-153)",
    )
    parser.add_argument(
        "--cap", type=float, default=CAP_USD, help="the most the run may cost, in dollars (default 0.25)"
    )
    parser.add_argument("--out", type=Path, default=Path("critic_trial.json"), help="the report")
    args = parser.parse_args(argv)
    if args.model:
        os.environ[critic.MODELS["gemini"][0]] = args.model
    if args.thinking_level:
        os.environ[ideas_models.CRITIC_THINKING_SETTING] = args.thinking_level
    # The level every call will carry: the flag's, or the environment's without it, as the Critic reads it.
    try:
        thinking = ideas_models.thinking_level_of("critic", os.environ)
    except ValueError as error:
        raise SystemExit(f"{error}. Nobody was asked.") from None
    made = cases()
    planned = plan(made, critic.model_name("gemini"), args.repeats)
    if thinking is not None:
        planned["thinking_level"] = thinking
    print(f"Plan, estimated: {json.dumps(planned)}")
    if not args.run:
        return 0

    money = Money(planned["model"], args.cap)
    gemini_helper.record_llm_call = money.count
    rows = run_trial(made, args.repeats, money=money)
    used = {**money.tokens, "usd": round(money.spent, 4), "cap": args.cap}
    report = {"plan": planned, "used": used, "seconds": seconds_by_size(rows), "counts": total(rows), "sets": rows}
    args.out.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    for name, number in report["counts"].items():
        print(f"{number:5} {name}")
    for size, took in report["seconds"].items():
        print(f"{size}: {took['calls']} calls, median {took['median']:.1f} s, longest {took['longest']:.1f} s")
    print(f"Used: {used}")
    for row in rows:
        for line in row.get("wrong", []) or ([row["problem"]] if "problem" in row else []):
            print(f"  {row['set']}: {line}")
    print(f"Report: {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
