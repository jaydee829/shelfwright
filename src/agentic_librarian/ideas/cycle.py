"""The app's own search for books, run by code: ideas, the catalog, the web, one answer (GH #347, ADR-124).

`find_books` is the Librarian's one tool for finding books with `CHAT_IDEAS` on. The Librarian decides WHEN to look and
says what the reader means; everything after that is fixed:

1. **Ideas.** The Analyst thinks up three (`analyst`), from the reader's message, the Librarian's reading, the
   profile and the books offered before. A limit of the reader's that it dropped is put back, a refusal of its own
   that nobody gave is not applied (GH #433), and an idea that is itself something they refuse is dropped.
2. **Side by side:** the catalog is searched for all three (`search`), and the web is asked for each of them
   (`web`), always: the owner's decision of 2026-12-28.
3. **What the web named is looked up** as soon as its idea's answer is there (`finds`), until one book may be offered,
   or two for an idea that the catalog does not meet (GH #414).
   With ``CHAT_FINDING_SCOUTS`` on, Hardcover and Open Library are asked for each idea beside the web (`scouts`, GH #360,
   ADR-131), and what the three name is looked up as one list.
4. **The Critic** (`critic`), with `CHAT_CYCLE_CRITIC` on: every book that may be offered is held against what the
   reader asked for, refused and dislikes, and the good ones are ranked (GH #360, ADR-130). Off, code's own order holds.
5. **One answer** (`reply`): the books in order, a few in reserve, and what nobody could check.

The design's two rounds are not built: a new version of an idea that found nothing (Rethink) would come between 3 and
4, and a substitute for an idea whose books the Critic all left out (Substitute) between 4 and 5.

**Time.** One limit for the search, and a share of it for each part (`Limits`), so that a part that does not answer is
left behind at its share. The shares of the parts that follow each other add up to the whole, so a part that uses all
of its share takes nothing from the next. A search that starts with less than the whole (the second of a reply) holds
the web to the 8 s it had before ADR-147 when its longer share would leave the look-up too little (`web_seconds`). The
Critic's share comes on top, so that it is there however slow the others were. What is late is left out, and the
answer says so.

**Failure.** Every part can fail by itself, and the others go on. Without ideas it is today's search of the
catalog with the Librarian's words, its books held against the same rules. Without the Critic it is code's own order,
with every book marked unchecked. `find_books` never raises, but for a missing reader (ADR-048).

**What the reader refuses** holds for the whole turn, whoever read it (`TurnState`). When the same thing is asked for as
well, see `_settle`.

**The end of the turn.** When the reader goes away no step begins any more, no further book source is asked, and
nothing is stored (`core/background.py`). A request that has been sent is not taken back: it ends at its own limit, and
is metered if the instance lets its thread finish (Cloud Run may stall one that is left behind after the response).

**Sessions.** None is open in a thread that asks a model, the web or a book source. The catalog's search has its own
thread and session, for a tenth of a second or so, while the web is asked in others.

No reader's text leaves this module but in the answer: the log line and the trace hold counts and seconds.
It imports no agent framework. Whoever runs the conversation runs the helpers (`TurnState.provider`).
"""

from __future__ import annotations

import logging
import time
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from concurrent.futures import Future
from dataclasses import dataclass, field, replace
from datetime import date
from typing import Any, TypeVar
from uuid import UUID

from agentic_librarian.agents import switches
from agentic_librarian.agents.candidates import curate_candidates
from agentic_librarian.agents.loaded_cache import bound_load
from agentic_librarian.chat import brief
from agentic_librarian.core import background, request_tally, turn_context
from agentic_librarian.core.background import TimeLeft
from agentic_librarian.core.user_context import get_required_user_id
from agentic_librarian.ideas import critic, reply
from agentic_librarian.ideas import names as catalog_names
from agentic_librarian.ideas.analyst import IdeasRequest, think_up_ideas
from agentic_librarian.ideas.answer import Brainstorm, Idea, goes_far_enough, without_ideas
from agentic_librarian.ideas.critic import CriticRequest
from agentic_librarian.ideas.finds import LookedUp, Reader, Seeking, look_up_finds
from agentic_librarian.ideas.names import NO_NAMES, CatalogNames
from agentic_librarian.ideas.phrases import (
    _NO,
    Dictionary,
    Tags,
    ToCheck,
    _singular,
    fold,
    held_beside_a_wish,
    idea_is_refused,
    names_the_request,
    plain_refusal,
    plain_refusals,
    plain_wish,
    plainly_asks_for,
    read_request,
    reader_asks_for,
    refusals_missing,
    refused_said,
    refused_thing,
    refused_things,
    wishes_naming,
    words,
)
from agentic_librarian.ideas.record import Record, publish
from agentic_librarian.ideas.reply import IN_RESERVE, ForIdea, Pick
from agentic_librarian.ideas.scouts import (
    HARDCOVER,
    MAX_LOOK_UPS,
    NAMES,
    OPEN_LIBRARY,
    WEB,
    Find,
    ScoutBook,
    ScoutError,
    Words,
    ask_hardcover,
    ask_hardcover_new_releases,
    ask_open_library,
    merge,
    rank_new,
    words_for,
)
from agentic_librarian.ideas.search import REREAD_YEARS, CatalogAnswer, FoundBook, WhyNot, check_books, search_for_ideas
from agentic_librarian.ideas.turn_state import MAX_CALLS, TurnState
from agentic_librarian.ideas.web import WebFinds, WebRequest, _years, ask_the_web
from agentic_librarian.mcp import server
from agentic_librarian.series.place import unplaced_reads

logger = logging.getLogger(__name__)

T = TypeVar("T")
# What may be offered, in order, but for the books that the turn has given already.
Among = Callable[[Sequence[reply.Given]], Iterable[Pick]]

DEFAULT_COUNT = 3
MAX_COUNT = server.MAX_PICKS_PER_CALL
# When the reader asks for books to read again: the rule of every other search (`reread_eligibility`).
REREAD_YEARS_WHEN_ASKED = 2.0


@dataclass(frozen=True)
class Limits:
    """How long the parts may take, in seconds.

    Each part is held to its own share and to what is left of the whole (`TimeLeft(share, within=whole)`), so no part
    and no search runs past the whole. The shares of the parts that follow each other add up to it: prepare 3, analyst
    7, web 15, look_up 12, 37 in all (ADR-147; the web's was 8 and the whole 30). So in a first search a part that
    uses all of its share leaves the next one all of its own: after names-and-profile, Analyst and web that each took
    all of their shares, the look-up still has its 12. The catalog and the scouts run beside the web and need no share
    of their own in the sum.

    A search that starts with less than the whole is the second of a reply (`turn`). There the web is given its time by
    `web_seconds`: with W s left when it is asked, min(W, max(8, min(15, W - 7))), so more than the 8 s it had before
    ADR-147 only while `look_up_kept` stays after it. W of 22 or more: the web 15; W between 15 and 22: W - 7 (13 for
    20), the look-up at least 7; W of 15 or less: 8, or W if less, as before, and the look-up what is left, which can be
    little or nothing, as before. In a first search W is at least 37 - 3 - 7 = 27, so the rule never acts there.

    The worst cases: a search 37 s, 44 with the Critic's 7 on top; the two searches of a reply 49, 63 with two Critic
    steps (were 30, 37, 42 and 56). A part that is ready sooner is used at once, so an ordinary reply is as quick as
    before. What the higher limits cost: a web request that does not answer at all holds its idea up to 15 s in a first
    search, 7 more than before, with nothing gained; and for the same slow parts a search can end up to 19 s later than
    before (names and profile 3, Analyst 7, a web answer at 14.9 and a look-up of its full 12 end at 37, where the web
    was cut at 8 and the search ended at about 18), usually with a web book for it, with none if the sources hang.

    Attributes:
        whole: One search, from the Librarian's call to its answer, but for the Critic.
        prepare: The catalog's names and the reader's profile. The names are there but for the first turn of a
            process, which waits two seconds for them at most; the profile is a handful of short statements.
        analyst: The ideas. The small model took 1.8 s in the trial and never more than 2.3; this leaves room for a
            second try. A stronger model took 6.4 s and up to 9.3: a change of model needs a look here.
        catalog: The catalog's search, beside the web. It takes less than half a second.
        web: The most the web's answer for one idea may take, one number for every provider (ADR-147): an answer that
            is ready sooner is used at once. On Gemini the chat's Explorer takes 1.9 s. On Claude six requests sent as
            the cycle sends them (31 Dec 2026, #190) took 5.3, 7.4, 7.9, 8.7, 9.6 and 12.0 s; at 8 s, 5 of 6 in the
            smoke run before were late. 15 s leaves 3 over the slowest of six. Given only as `web_seconds` allows. A
            provider's second try after an error that may pass starts only with 3.5 s of the request's time left
            (`gemini_helper`, `claude_helper`): within 11.5 s of a first try given 15, within 4.5 of one given 8. On the
            live path for Gemini, and for Claude in the web chat for accounts on its allow-list (empty by default,
            ADR-144) and in the eval.
        web_at_least: The 8 s the web had before ADR-147, which it never has less of (`web_seconds`).
        look_up_kept: What stays for the look-up when the web is given more than ``web_at_least``. A new book took
            5.0 s to look up in the first look of #347, 7.2 at most; in the second look 4.6 (median) and 6.9 at most,
            with the sources still asked one after another (ADR-124's note of 2026-12-29 in decisions.md). The tail
            after the sources answered, the write and the check, is 1 to 1.5 s (`finds.SECOND_FIND_GRACE`); whether
            the figures above include it is not recorded. 7 s hold one look-up of a new book at its usual time, and
            nearly the slowest seen; not a second after a first that fell, which needs the whole ``look_up``.
        look_up: Looking up what the web named for one idea. A book new to the catalog took 5.0 s to look up in the
            first look (#347), 7.2 at most, and the sources are asked one after another: this is room for a second
            look-up after a first that fell, which 7 s were not (17 of 18 ideas had a find, 13 kept one).
        scouts: Hardcover and Open Library for one idea, beside the web and counted from the same moment
            (``CHAT_FINDING_SCOUTS``). In the trial Hardcover took half a second and Open Library up to 2.3. Their finds
            are looked up after the web's answer, so they cost time only when the web answers sooner than this, and a
            web request that hangs holds them back until its own time is up: up to 15 s in a first search, 8 before
            ADR-147.
        critic: The Critic, beside the whole: about 700 tokens of answer, three seconds at the Analyst's pace, and room
            for a second try. Not measured. With it a search takes 44 seconds at most, and the two searches of a turn 63:
            far below the 300 after which Cloud Run ends a request, and the eval's timeout of a turn.
        turn: All searches of a turn together, so that a second one after a slow first is a short one: it has 12
            seconds after a first that used all of its 37. With so little left the web gets 8 at most (`web_seconds`,
            as before ADR-147), and the look-up what the Analyst and the web leave.
        worth_asking: No model and no web search is asked with less than this left of the whole: it is paid for, and
            an answer would rarely come in time. A web request asked with a little more gets all that is left
            (`web_seconds`, as before ADR-147), so what it names may have no time to be looked up. (`gemini_helper`
            holds a second try to as much.)
    """

    whole: float = 37.0
    prepare: float = 3.0
    analyst: float = 7.0
    catalog: float = 8.0
    web: float = 15.0
    web_at_least: float = 8.0
    look_up_kept: float = 7.0
    look_up: float = 12.0
    scouts: float = 4.0
    critic: float = 7.0
    turn: float = 49.0
    worth_asking: float = 3.0


LIMITS = Limits()


def web_seconds(left: float, limits: Limits) -> float:
    """The time one idea's web request may take, from what is left of the whole when it is asked (ADR-147).

    Up to `Limits.web` while that still leaves `Limits.look_up_kept` for looking up what it names; otherwise the
    `Limits.web_at_least` it had before ADR-147; never more than is left, and never negative. So the web never has less
    than it had before the longer share (8 s, or what is left), and has more only when the look-up keeps its time.

    Args:
        left: Seconds left of the whole.
        limits: The limits.

    Returns:
        The seconds the request may take.
    """
    return max(0.0, min(left, limits.web, max(limits.web_at_least, min(limits.web, left - limits.look_up_kept))))


def find_books(
    request: str, count: int = DEFAULT_COUNT, avoid: list[str] | None = None, rereads: bool = False
) -> dict[str, Any]:
    """Look for books to suggest to the reader. It thinks up three ideas for them, looks for each in the
    catalog and on the web, leaves out what may not be offered (read, on their list, marked Not for me, offered
    lately, a later volume), and returns books in the order to present them. At most twice in one reply.

    Args:
        request: What the reader means, in a sentence or two, with what matters from earlier in the
            conversation. The app adds their own message, their reading and the books offered before.
        count: How many books they want; 3 unless they name another number.
        avoid: Everything they have said in this whole conversation that they do not want, unless they have
            taken it back since. One thing each ("romance", "gore"): the thing alone, never the reason or a
            person, because a web search is given these words.
        rereads: True only when they ask for books they have read before.

    Returns:
        books: present these, in this order. in_reserve: for a book that has to go. ideas: what each book was
        found for, with why it suits this reader. nothing_found: ideas without a book, with the nearest ones, which
        are no matches. asked_for and to_avoid: what the reader asked for and refused, and how much of it our tags
        can tell. unsettled: what is both asked for and refused, and what was done. left_out: how many books were
        left out, and why. missing: what did not work this time.
    """
    user_id = get_required_user_id()  # before try: an unset context must raise, not soft-fail (ADR-048)
    state = turn_context.search_state() or TurnState()
    limits = list(map(plain_refusal, _texts(avoid)))
    passed_now = frozenset(map(refused_thing, limits))
    begun = state.begin(limits)
    if begun is None:
        return {"books": [], "missing": [f"Nothing was searched: {MAX_CALLS} searches in one reply is the most."]}
    number, limits = begun
    record = Record(number)
    seconds = min(LIMITS.whole, LIMITS.turn - state.spent)
    hardcover = request_tally.Tally()
    if seconds < LIMITS.worth_asking:
        record.late.append("search")
        publish(record)
        return {"books": [], "missing": ["Nothing was searched: this reply has no time left for another search."]}
    try:
        step = _Search(
            user_id=user_id,
            state=state,
            request=request if isinstance(request, str) else "",
            count=min(server._as_limit(count, DEFAULT_COUNT) or DEFAULT_COUNT, MAX_COUNT),
            limits=limits,
            passed_now=passed_now,
            rereads=rereads is True,
            record=record,
            whole=TimeLeft(seconds),
            with_critic=switches.cycle_critic_on(),
            with_scouts=switches.finding_scouts_on(),
        )
        if not step.with_scouts:
            return step.run()
        with request_tally.counting(hardcover):
            return step.run()
    except Exception as error:  # noqa: BLE001 - the Librarian can still talk with the reader
        # The kind and the place, never the message: it can hold the reader's words.
        logger.warning("the search for books failed (%s at %s)", type(error).__name__, server._raised_at(error))
        record.failed.append("search")
        return {"books": [], "missing": ["The search for books did not work this time. Nothing was found."]}
    finally:
        record.reader_left = turn_context.is_turn_over()
        if switches.finding_scouts_on():
            # Late threads may still add theirs: this is what the search had sent when it answered.
            record.hardcover = hardcover.counts()
        record.seconds["whole"] = record.elapsed()
        # Not the Critic's: its share is there for every search, and a second one is not to be shorter for it.
        state.add_time(record.seconds["whole"] - record.seconds.get("critic", 0.0))
        publish(record)


# --- the steps ----------------------------------------------------------------------------------------------------------


@dataclass
class _OnTheWeb:
    """What the web gave for one idea, filled in by its own thread. ``stage`` is what that thread came to.

    With the finding scouts: ``web_problem`` is what went wrong with the web when the book sources' finds were looked up
    all the same, ``words`` who chose the words they were asked by, ``scouts`` what each source did, and ``merged`` how
    many books the three named together, ``named_by_two`` how many of them more than one did.
    """

    stage: str = "web"
    named: int = 0
    seconds_web: float = 0.0
    seconds_look_up: float = 0.0
    problem: str = ""
    looked_up: LookedUp = field(default_factory=LookedUp)
    web_problem: str = ""
    words: str | None = None
    scouts: dict[str, dict[str, Any]] = field(default_factory=dict)
    sent: tuple[str, ...] = ()
    asked_web: bool = False
    merged: int = 0
    named_by_two: int = 0

    def scouts_so_far(self) -> dict[str, dict[str, Any]]:
        """What each source did, in a copy that no thread is still writing to. A source that was asked and has no entry
        yet belongs to a thread that is late: it is late too."""
        did = dict(self.scouts)  # one step under the GIL, unlike a walk through the items
        return {**{source: {"asked": True, "problem": "late"} for source in self.sent}, **did}


@dataclass
class _Scouting:
    """The book sources asked for one idea: their answers to come, and until when they are waited for.

    An answer that came after ``deadline`` is late, even when it is there by the time the web has answered: its source's
    four seconds do not grow with the web's. When it came is part of the answer itself (`_timed`).
    """

    words: Words | None
    asked: dict[str, Future[tuple[Any, float, float]]]
    time_left: TimeLeft
    deadline: float


def _without_names_taken_back(entry: str, gone: Collection[frozenset[str]], dictionary: Dictionary) -> str:
    """A "non-" beside a wish without the names that the Librarian took back: "fantasy" for "non-romance fantasy" once
    romance is gone, so that it is let go like any other refusal (GH #407). Any other entry as it is."""
    names, wish = held_beside_a_wish(entry, dictionary)
    kept = [name for name in names if refused_thing(name) not in gone]
    return entry if len(kept) == len(names) else " ".join([*(f"non-{name}" for name in kept), wish])


def _without_things_taken_back(refusal: str, gone: Collection[frozenset[str]], dictionary: Dictionary) -> str | None:
    """A refusal without the things in it that the Librarian took back: "romance" for "romance or war" once war is
    gone, which refuses {romance, war} as a whole and so was never let go (GH #409). None when all of it was taken
    back; a wish ("nothing but horror") and any refusal that keeps all its things as it is."""
    if refused_thing(refusal) in gone:
        return None
    if plain_wish(refusal) != refusal.strip():
        return refusal
    things = refused_things(refusal, dictionary)
    kept = [thing.strip() for thing in things if refused_thing(thing) not in gone]
    if len(kept) == len(things):
        return refusal
    return " or ".join(kept) or None


@dataclass
class _Search:
    """One search for books."""

    user_id: UUID
    state: TurnState
    request: str
    count: int
    limits: Sequence[str]
    rereads: bool
    record: Record
    whole: TimeLeft
    with_critic: bool = False
    with_scouts: bool = False
    passed_now: frozenset[frozenset[str]] = frozenset()
    missing: list[str] = field(default_factory=list)
    unsettled: list[str] = field(default_factory=list)
    critic_left_out: Counter[str] = field(default_factory=Counter)
    _taste: Future[critic.Taste] = field(default_factory=Future)
    _new_releases: Future[tuple[Any, float, float]] | None = None
    today: date = field(default_factory=turn_context.get_today)

    def run(self) -> dict[str, Any]:
        """The steps in their order."""
        self.state.at_step("Analyst")
        if self.with_critic:  # read beside the others, long before it is needed
            self._taste = self._start(self._read_taste, "taste")
        names, profile = self._prepare()
        brainstorm = self._think_up_ideas(names, profile)
        if brainstorm is None:
            message = turn_context.get_reader_message() or ""
            for limit in self.limits:
                if refused_thing(limit) not in self.state.in_doubt() and plainly_asks_for(message, limit):
                    self._hold_in_doubt(limit)  # with nobody to read the message, code alone gives up nothing
            return self._without_ideas(
                without_ideas(avoid=self.limits),
                names,
                "No ideas could be thought up: these books come from a plain search of our catalog, and the web was"
                " not asked.",
                nobody_read_it=True,
            )
        brainstorm = self._leave_out_refused_ideas(brainstorm, names)
        if not brainstorm.ideas:
            return self._without_ideas(
                brainstorm,
                names,
                "So these books come from a plain search of our catalog, and the web was not asked.",
            )
        self._note_ideas(brainstorm, profile)

        self.state.at_step("get_recommendation_candidates")
        self.state.at_step("Explorer")
        started = time.monotonic()
        if self.with_scouts and brainstorm.recent:  # one list for the whole search, which each idea ranks for itself
            self._new_releases = self._start(
                lambda: _timed(lambda: ask_hardcover_new_releases(self.today), role="scouts"), "hardcover"
            )
        catalog = self._start(lambda: self._search_catalog(brainstorm, names), "catalog")
        for_the_catalog = TimeLeft(LIMITS.catalog, within=self.whole)
        seeking = Seeking.all_of(len(brainstorm.ideas))
        reader = Reader(
            self.user_id, self.today, brainstorm, names, self.state, seeking=seeking, search=self.record.call
        )
        on_the_web = [_OnTheWeb() for _ in brainstorm.ideas]
        ours = _Ours(catalog, for_the_catalog)
        asked = [
            self._start(lambda n=n, one=one: self._ask_the_web(n, one, reader, ours), "web")
            for n, one in enumerate(on_the_web)
        ]
        # Each of them keeps to its own two limits. This one is for a thread that is stuck between them.
        TimeLeft(LIMITS.web + LIMITS.look_up, within=self.whole).wait(*asked)
        for_the_catalog.wait(catalog)
        found = self._what_came(brainstorm, catalog, on_the_web, asked)
        self.record.seconds["search"] = round(time.monotonic() - started, 2)
        return self._hand_over(brainstorm, names, *found)

    # --- 1. the ideas

    def _prepare(self) -> tuple[CatalogNames, dict | None]:
        """What the Analyst is told about the catalog and the reader."""
        names = self._start(catalog_names.for_turn, "names")
        profile = self._start(server.get_reader_profile, "profile")
        TimeLeft(LIMITS.prepare, within=self.whole).wait(names, profile)
        known = self._came(names, "names")
        read = self._came(profile, "profile")
        if read is not None and "error" in read:
            self.record.failed.append("profile")
            read = None
        if read is None:
            self.missing.append("Their reading history could not be read: the ideas rest on their message alone.")
        self.record.seconds["prepare"] = self.record.elapsed()
        return known or NO_NAMES, read

    def _think_up_ideas(self, names: CatalogNames, profile: dict | None) -> Brainstorm | None:
        message = turn_context.get_reader_message() or ""
        # The limits come first: a long reading is cut at its end.
        parts = [f"They do not want: {', '.join(self.limits)}."] if self.limits else []
        reading = " ".join([*parts, self.request])
        started = time.monotonic()
        if self.whole.seconds() < LIMITS.worth_asking:
            self.record.missed("analyst", late=True)
            return None
        answer = think_up_ideas(
            IdeasRequest(message or self.request, reading, profile, self.state.offered_so_far()),
            names,
            seconds=TimeLeft(LIMITS.analyst, within=self.whole).seconds(),
            provider=self.state.provider,
            with_words=self.with_scouts,
        )
        self.record.seconds["analyst"] = round(time.monotonic() - started, 2)
        if answer.data is None:
            self.record.missed("analyst", late=answer.detail == "TimeoutError")
            return None
        answer = self._without_refusals_nobody_gave(answer.data, message)
        return self._settle(self._without_the_request(answer, message), message, names)

    def _without_refusals_nobody_gave(self, answer: Brainstorm, message: str) -> Brainstorm:
        """The Analyst's answer without a refusal of its own that nobody gave (GH #433). Applied, it left out books
        for something the reader never refused ("surprise me" read as a refusal of what they usually read).

        A refusal stands when it shares a word, as `refused_thing` reads it, with what somebody gave: the reader's
        message, the Librarian's words for the request, or the refusals it passed on or an earlier search of the turn
        held to. A DISLIKED entry of the profile is no such source: a kind of book the reader rated low may steer the
        ideas but never becomes a refusal (GH #258). One shared word is enough ("sad endings" for "nothing sad"), so
        that whenever in doubt the refusal is applied, as before. Residuals: a refusal the Analyst put wholly in words of
        its own ("graphic violence" for "nothing gory") is dropped when the Librarian did not pass the reader's own on;
        an invented one that happens to share a word with any of these is applied.

        A refusal of words that say little by themselves ("novels") is read by its letters (`refused_thing`), which no
        word of a text is: it stands when a word of the message or the request is written so, singular or plural.
        """
        texts = (message, self.request)
        # A refusing word ("no") shares nothing: "No idea what I want" gave no "books with no happy ending".
        given = {
            word
            for word in set().union(*map(words, texts), *map(refused_thing, self.limits))
            if not _NO.fullmatch(word)
        }
        written = {_singular(fold(word)) for text in texts for word in text.split()}

        def stands(limit: str) -> bool:
            thing = refused_thing(plain_refusal(limit))
            return bool(thing & given) or {_singular(letters) for letters in thing} <= written

        kept = [limit for limit in answer.avoid if stands(limit)]
        # A count only: the entries are model text that can repeat the reader's words.
        self.record.request["avoid_nobody_gave"] = len(answer.avoid) - len(kept)
        return answer.model_copy(update={"avoid": kept})

    def _without_the_request(self, answer: Brainstorm, message: str) -> Brainstorm:
        """The Analyst's answer without a refusal of its own that is what the request asks for (GH #416). Held to, it
        left out every book of what was asked ("science fiction" in avoid beside a wish for science fiction). One that
        the Librarian passed on is kept: it knows the chat, and `_settle` asks it."""
        passed_on = set(map(refused_thing, self.limits))
        said = (message, self.request)
        kept = [
            limit
            for limit in answer.avoid
            if refused_thing(plain_refusal(limit)) in passed_on
            or not names_the_request(plain_refusal(limit), answer.asked_for, said)
        ]
        # A count only: the entries are the reader's words.
        self.record.request["avoid_of_the_request"] = len(answer.avoid) - len(kept)
        return answer.model_copy(update={"avoid": kept})

    def _settle(self, answer: Brainstorm, message: str, names: CatalogNames) -> Brainstorm:
        """The Analyst's reading with every refusal of the turn in it. The Analyst writes the two lists that everything
        after it goes by, and it can drop a refusal that was made earlier in the chat.

        **When a wish names what a refusal names,** the reader may have changed their mind, or somebody may have
        misread them. Wherever the refusal was written (`avoid`, the Analyst's avoid list or among its wishes), it is
        settled by `_settle_collision` (ADR-143): held for the whole reply, or, for a refusal on an avoid list that the
        reader's latest message plainly asks for, questioned: the Librarian, who knows the chat, is told, and has the last
        word: what it passes on after that stands, and what it leaves out is gone, whatever the Analyst reads. One that a
        limit of the turn holds may be given up at once, when a wish names that thing and no more AND the reader's OWN
        message asks for it plainly (`phrases.plainly_asks_for`), but never one the Librarian passes in this call, one
        held so earlier in the turn, or one the Analyst also wrote among its wishes.
        """
        passed_on, decided = set(map(refused_thing, self.limits)), self.state.in_doubt()
        gone = decided - passed_on
        dictionary = names.dictionary
        read = [
            left
            for limit in map(plain_refusal, answer.avoid)
            if (left := _without_things_taken_back(limit, gone, dictionary)) is not None
        ]

        # Compared as the catalog's names read it: "non-war fiction" refuses war, not {war, fiction} (GH #407); and
        # thing by thing: "no romance or war" is "no romance" once war is taken back (GH #409).
        def released(plain: str) -> str | None:
            refused = refused_said(plain, dictionary)
            left = _without_things_taken_back(refused, gone, dictionary)
            return None if left is None else plain if left == refused else f"no {left}"

        asked_for = []
        for said in (_without_names_taken_back(said, gone, dictionary) for said in answer.asked_for):
            parts = [part.strip() for part in said.split(",") if part.strip()]
            if plain_refusals([said], dictionary):
                said = released(said)
            elif len(parts) > 1 and len(plain_refusals(parts, dictionary)) == len(parts):
                # "No war, no romance": each part a plain refusal of its own, let go part by part.
                kept = [left for left in map(released, parts) if left is not None]
                said = said if kept == parts else ", ".join(kept) or None
            if said is not None:
                asked_for.append(said)
        put_back = refusals_missing(self.limits, asked_for, read, dictionary)
        # A plain refusal among the wishes ("non-war books", "no gore") is held as the thing it refuses, under to_avoid:
        # what the Librarian, the eval, the Analyst of the next search and the web read (review of PR #388). So is a name
        # held beside a wish ("romance" of "non-romance fantasy"): else the next search, asked for fantasy, offers
        # romances (GH #407).
        plain = [refused_said(entry, dictionary) for entry in plain_refusals(asked_for, dictionary)]
        plain += [name for entry in asked_for for name in held_beside_a_wish(entry, dictionary)[0]]
        # Never let go in this search, whatever the message says (ADR-143): what the Librarian passes in this very call,
        # what an earlier search of the turn held for the whole reply, and a refusal among the wishes, which main never
        # questioned either.
        firm = self.passed_now | self.state.held_firmly() | set(map(refused_thing, plain))
        avoid = []
        collisions: Counter[str] = Counter()
        for limit in dict.fromkeys([*read, *put_back]):
            thing = refused_thing(limit)
            wishes = [] if thing in decided else wishes_naming(limit, asked_for)
            if thing in passed_on and thing not in firm and thing in wishes and plainly_asks_for(message, limit):
                self.state.doubt(limit)
                collisions["given_up"] += self.state.first_collision(limit)
                self.unsettled.append(
                    f'"{limit}" was in avoid, and the reader asks for it in this message: no book was left out for it.'
                    " If they still refuse it, pass it on again."
                )
            else:
                avoid.append(limit)
                if wishes:
                    among_wishes = thing in set(map(refused_thing, plain))
                    # A thing held firmly by an earlier search is not asked about again. With two searches a reply and
                    # one message, the same message would come to the same answer, so no test can see this rule; it
                    # stands so that the hold does not rest on that.
                    may_ask = thing not in self.state.held_firmly() and not among_wishes
                    way = self._settle_collision(limit, message, may_ask=may_ask, among_wishes=among_wishes)
                    collisions[way] += self.state.first_collision(limit)
        held = {refused_thing(limit) for limit in avoid}
        for said in plain:
            thing = refused_thing(said)
            if thing not in held:
                avoid.append(said)
                held.add(thing)
                # As on main it is never questioned; what is new is that the Librarian is told (GH #409, gap 2).
                if thing not in decided and wishes_naming(said, asked_for):
                    way = self._settle_collision(said, message, may_ask=False, among_wishes=True)
                    collisions[way] += self.state.first_collision(said)
        self.record.request["refusals_put_back"] = len(put_back)
        self.record.request["unsettled"] = len(self.unsettled)
        # Counts only, each refusal once a turn: how often a wish named it, and which way it went (ADR-143). "Given up" is
        # ADR-124's give-up at once, which asks nobody.
        for way in ("held", "asked", "given_up"):
            self.record.request[f"collisions_{way}"] = collisions[way]
        self.state.hold_to(avoid)
        return answer.model_copy(update={"asked_for": asked_for, "avoid": avoid})

    def _settle_collision(self, limit: str, message: str, *, may_ask: bool, among_wishes: bool = False) -> str:
        """A refusal that a wish names (ADR-143, rule C, the owner's decision of 2026-12-31). One on an avoid list
        (``may_ask``) is questioned only when the reader's latest message plainly asks for the thing
        (`phrases.reader_asks_for`, narrow on purpose): it is held in this search and the Librarian is asked
        (`_hold_in_doubt`). Else it holds for the whole reply (`TurnState.hold_firmly`) and the Librarian is told so; its
        silence in a second search does not let it go, since nothing put it in doubt. A wrong "held" costs a second
        message, a wrong "taken back" breaks a promise. One the Analyst wrote among its wishes (``among_wishes``) holds
        whatever the message says, and the Librarian's note says so. Returns which: "asked" or "held"."""
        if may_ask and reader_asks_for(message, limit):
            self._hold_in_doubt(limit)
            return "asked"
        self.state.hold_firmly(limit)
        why = (
            "is both asked for and written among what the reader refuses"
            if among_wishes
            else "is both asked for and refused, and the reader's latest message does not plainly ask for it"
        )
        self.unsettled.append(
            f'"{limit}" {why}: the refusal holds for this whole reply, and every book that shows it was left out. If'
            " the reader may want it after all, say so or ask them."
        )
        return "held"

    def _hold_in_doubt(self, limit: str) -> None:
        """Hold to a refusal that the reader may have taken back, and tell the Librarian, who knows the chat. If it
        does not pass it on again, the next search of the turn gives it up."""
        self.state.doubt(limit)
        self.unsettled.append(
            f'"{limit}" is both asked for and refused: every book that shows it was left out. If the reader has'
            " taken the refusal back, search again without it in avoid."
        )

    def _leave_out_refused_ideas(self, brainstorm: Brainstorm, names: CatalogNames) -> Brainstorm:
        """The Analyst's answer without the ideas that are themselves what the reader refuses. It has not read a limit
        that it dropped, and the web would be asked for the very thing. `_settle` has written every plain refusal among
        the wishes into ``avoid`` as the thing it refuses."""
        refusals = list(brainstorm.avoid)
        kept = [
            idea for idea in brainstorm.ideas if not idea_is_refused(refusals, idea.kind, idea.tropes, names.dictionary)
        ]
        fell = len(brainstorm.ideas) - len(kept)
        self.record.request["ideas_refused"] = fell
        if fell:
            self.missing.append(
                f"{fell} of the {len(brainstorm.ideas)} ideas had something in it that the reader refuses, and"
                " nothing was looked for."
            )
        return brainstorm.model_copy(update={"ideas": kept})

    def _note_ideas(self, brainstorm: Brainstorm, profile: dict | None) -> None:
        in_profile = None if profile is None else [entry["trope"] for entry in profile.get("tropes", ())]
        self.record.request |= {
            "open": not brainstorm.asked_for,
            "recent": brainstorm.recent,
            "asked_for": len(brainstorm.asked_for),
            "to_avoid": len(brainstorm.avoid),
            "stretches": sum(idea.reach == "stretch" for idea in brainstorm.ideas),
        }
        self.record.ideas = [
            {
                "reach": idea.reach,
                "beyond_profile": None if in_profile is None else goes_far_enough(idea, in_profile),
            }
            for idea in brainstorm.ideas
        ]

    # --- 2. the catalog and the web

    def _search_catalog(self, brainstorm: Brainstorm, names: CatalogNames) -> CatalogAnswer:
        started = time.monotonic()
        with server.db_manager.get_session() as session:
            bound_load(session)  # a stuck statement ends by itself, whether or not somebody still waits
            found = search_for_ideas(
                session,
                user_id=self.user_id,
                brainstorm=brainstorm,
                names=names,
                today=self.today,
                reread_years=REREAD_YEARS_WHEN_ASKED if self.rereads else REREAD_YEARS,
            )
        self.record.seconds["catalog"] = round(time.monotonic() - started, 2)
        return found

    def _ask_the_web(self, number: int, one: _OnTheWeb, reader: Reader, ours: _Ours) -> None:
        """One idea on the web, and with the finding scouts at the book sources beside it; then its finds in the
        catalog."""
        try:
            self._ask_the_web_for(number, one, reader, ours)
        finally:
            reader.seeking.settled(number)  # also when nothing was looked up: no other idea waits for it

    def _ask_the_web_for(self, number: int, one: _OnTheWeb, reader: Reader, ours: _Ours) -> None:
        brainstorm = reader.brainstorm
        idea = brainstorm.ideas[number]
        started = time.monotonic()
        if self.whole.seconds() < LIMITS.worth_asking:
            one.problem = "late"
            return
        scouting = self._send_scouts(idea, brainstorm, one, reader.names.dictionary) if self.with_scouts else None
        one.asked_web = True
        answer = ask_the_web(
            WebRequest(
                idea=idea,
                asked_for=brainstorm.asked_for,
                avoid=brainstorm.avoid,
                recent=brainstorm.recent,
                offered=self.state.offered_so_far(),
                today=self.today,
            ),
            seconds=web_seconds(self.whole.seconds(), LIMITS),
            provider=self.state.provider,
        )
        one.seconds_web = round(time.monotonic() - started, 2)
        if answer.data is None:
            problem = "late" if answer.detail == "TimeoutError" else "failed"
            if scouting is None:
                one.problem = problem
                return
            one.web_problem = problem  # what the book sources named is looked up all the same
        else:
            one.named = len(answer.data.books)
        finds: Sequence[Find] = (
            answer.data.books
            if scouting is None
            else self._with_the_scouts(idea, answer.data, scouting, brainstorm, one, reader.names.dictionary)
        )
        one.stage = "look_up"
        started = time.monotonic()
        # In a thread of its own, because a source that does not answer cannot be stopped, only left behind.
        time_left = TimeLeft(LIMITS.look_up, within=self.whole)
        most = None if scouting is None else MAX_LOOK_UPS
        looking = background.start(
            lambda: look_up_finds(
                finds,
                idea,
                reader,
                time_left,
                one.looked_up,
                number=number,
                most=most,
                second=lambda: ours.do_not_meet(number, TimeLeft(0.1, within=time_left)),
            ),
            "find-books-look-up",
        )
        if not time_left.wait(looking):
            one.problem = "late"
        one.seconds_look_up = round(time.monotonic() - started, 2)

    def _send_scouts(self, idea: Idea, brainstorm: Brainstorm, one: _OnTheWeb, dictionary: Dictionary) -> _Scouting:
        """Ask the book sources for one idea, beside the web: Hardcover and Open Library by the idea's words, or for new
        releases Hardcover's list of them, which the search asked for once (`run`)."""
        words = words_for(idea, dictionary)
        one.words = words.origin if words else None
        asked: dict[str, Future[tuple[Any, float, float]]] = {}
        if brainstorm.recent:
            one.scouts[OPEN_LIBRARY] = {"asked": False, "why": "new_releases"}  # it could not name this month's
            if self._new_releases is not None:
                asked[HARDCOVER] = self._new_releases
        elif words is None:
            one.scouts |= {source: {"asked": False, "why": "no_words"} for source in (HARDCOVER, OPEN_LIBRARY)}
        else:
            asked[HARDCOVER] = self._start(
                lambda: _timed(lambda: ask_hardcover(idea, words, asked_for=brainstorm.asked_for), role="scouts"),
                "hardcover",
            )
            asked[OPEN_LIBRARY] = self._start(
                lambda: _timed(lambda: ask_open_library(idea, words), role="scouts"), "open-library"
            )
        one.sent = tuple(asked)
        time_left = TimeLeft(LIMITS.scouts, within=self.whole)
        return _Scouting(words, asked, time_left, deadline=time.monotonic() + time_left.seconds())

    def _with_the_scouts(
        self,
        idea: Idea,
        web: WebFinds | None,
        scouting: _Scouting,
        brainstorm: Brainstorm,
        one: _OnTheWeb,
        dictionary: Dictionary,
    ) -> list[ScoutBook]:
        """The finds of the web and of the book sources that answered in time, as one list (`scouts.merge`)."""
        scouting.time_left.wait(*scouting.asked.values())
        found: dict[str, Sequence[Find]] = {WEB: web.books if web else []}
        for source, future in scouting.asked.items():
            error = future.exception() if future.done() else TimeoutError()
            if error is None and future.result()[2] > scouting.deadline:
                error = TimeoutError()
            if error is None:
                came, seconds, _ = future.result()
                if source == HARDCOVER and brainstorm.recent:
                    others = [words_for(other, dictionary) for other in brainstorm.ideas if other is not idea]
                    came = rank_new(came, scouting.words, others=others)
                books = came
                found[source] = books
                none = {"why": "none_matched"} if source == HARDCOVER and brainstorm.recent and not books else {}
                one.scouts[source] = {"asked": True, "named": len(books), "seconds": seconds, **none}
                continue
            if isinstance(error, ScoutError):
                problem = error.kind
            elif isinstance(error, TimeoutError):
                problem = "late"
            else:
                logger.warning("asking %s for an idea failed (%s)", source, type(error).__name__)
                problem = "failed"
            one.scouts[source] = {"asked": problem != "not_asked", "problem": problem}
        merged = merge(found, recent=brainstorm.recent)
        one.merged, one.named_by_two = len(merged), sum(len(book.sources) > 1 for book in merged)
        return merged

    def _what_came(
        self,
        brainstorm: Brainstorm,
        catalog: Future[CatalogAnswer],
        on_the_web: Sequence[_OnTheWeb],
        asked: Sequence[Future[None]],
    ) -> tuple[list[ForIdea], list[LookedUp]]:
        """What is there when the time is up, and what is missing."""
        ours = self._came(catalog, "catalog")
        if ours is None:
            self.missing.append("Our own catalog could not be searched: every book here comes from the web.")
        ideas: list[ForIdea] = []
        looked_up: list[LookedUp] = []
        for number, (idea, one, thread) in enumerate(zip(brainstorm.ideas, on_the_web, asked, strict=True), start=1):
            came = one.looked_up.so_far()  # a thread that is late may still be writing
            problem = self._web_problem(number, one, came, thread)
            result = ours.ideas[number - 1] if ours else None
            kept = came.kept
            ideas.append(ForIdea(number, idea, result, kept, tuple(came.also)))
            looked_up.append(came)
            self.record.ideas[number - 1] |= {
                "good": result.good_count if result else None,
                "re_reads": len(result.re_reads) if result else None,
                "left_out": dict(result.left_out) if result else {},
                "unknown_tropes": len(result.unknown_tropes) if result else None,
                "web_named": one.named,
                "web_problem": problem,
                "looked_up": came.looked_up,
                "look_ups": came.each,
                "dropped": dict(came.dropped),
                "kept": None if kept is None else "new" if kept.new else "known",
                "also_kept": ["new" if also.new else "known" for also in came.also],
            }
            if self.with_scouts:
                self.record.ideas[number - 1] |= self._scouted(number, one, came)
        self.record.seconds["web"] = max(one.seconds_web for one in on_the_web)
        self.record.seconds["look_up"] = max(one.seconds_look_up for one in on_the_web)
        if self.with_scouts:
            self._tell_what_the_scouts_missed([idea["scouts"] for idea in self.record.ideas])
            self.record.scouts = _scouts_in_all([idea["scouts"] for idea in self.record.ideas], looked_up)
        return ideas, looked_up

    def _scouted(self, number: int, one: _OnTheWeb, came: LookedUp) -> dict[str, Any]:
        """What the finding scouts did for one idea, for the record: who was asked, what each named, how long it took,
        and which sources had named the book that was kept."""
        # Without time left for it the web was not asked, and the thread said so in `problem` (`_web_problem` notes it).
        web = {"asked": one.asked_web, "named": one.named, "seconds": one.seconds_web, **_problem(one.web_problem)}
        if one.web_problem:
            self.record.missed(f"web_{number}", late=one.web_problem == "late")
        scouts = one.scouts_so_far()
        for source, did in scouts.items():
            if did.get("problem") in ("late", "failed"):
                self.record.missed(f"{source}_{number}", late=did["problem"] == "late")
        kept = came.kept.find if came.kept else None
        return {
            "words": one.words,
            "scouts": {WEB: web, **scouts},
            "merged": one.merged,
            "named_by_two": one.named_by_two,
            "not_looked_up": came.not_looked_up,
            "kept_from": list(kept.sources) if isinstance(kept, ScoutBook) else None,
            "also_kept_from": [list(also.find.sources) for also in came.also if isinstance(also.find, ScoutBook)],
        }

    def _tell_what_the_scouts_missed(self, ideas: Sequence[Mapping[str, Mapping[str, Any]]]) -> None:
        """One sentence for each source and kind of trouble, with the ideas it hit: the Librarian is told what was not
        asked, and so is not among the books.

        Args:
            ideas: For each idea, what each source did (`_scouted`).
        """
        missed: dict[tuple[str, str], list[int]] = {}
        for number, scouts in enumerate(ideas, start=1):
            for source, did in scouts.items():
                if trouble := did.get("problem") or (did.get("why") == "none_matched" and "none_matched"):
                    missed.setdefault((source, trouble), []).append(number)
        for (source, trouble), numbers in missed.items():
            ideas = f"idea {numbers[0]}" if len(numbers) == 1 else f"ideas {', '.join(map(str, numbers))}"
            if trouble == "none_matched":
                theirs = "its" if len(numbers) == 1 else "their"
                self.missing.append(f"For {ideas} {NAMES[source]} had no new release of {theirs} kind.")
                continue
            what = {
                "late": "did not answer in time",
                "failed": "did not answer this time",
                "not_asked": "was not asked this time",
            }[trouble]
            self.missing.append(f"For {ideas} {NAMES[source]} {what}: what it holds is not among these books.")

    def _web_problem(self, number: int, one: _OnTheWeb, came: LookedUp, thread: Future[None]) -> str | None:
        """What went wrong for one idea on the web, noted and told."""
        error = thread.exception() if thread.done() else TimeoutError()
        if isinstance(error, TimeoutError):
            stage, problem = one.stage, "late"
        elif error is not None:
            logger.warning("asking the web for an idea failed (%s)", type(error).__name__)
            stage, problem = one.stage, "failed"
        elif one.problem:
            stage, problem = one.stage, one.problem
        elif came.dropped["late"] or (came.kept is None and came.dropped["failed"]):
            stage, problem = one.stage, "late" if came.dropped["late"] else "failed"
        else:
            return None
        self.record.missed(f"{stage}_{number}", late=problem == "late")
        if came.kept is not None:
            return f"{stage} {problem}"  # only a second find was left out: the idea has its book, nothing to tell
        how = "in time" if problem == "late" else "this time"
        named = "the books found outside our catalog" if self.with_scouts else "the web named books that"
        self.missing.append(
            f"For idea {number} the web did not answer {how}."
            if stage == "web"
            else f"For idea {number} {named} could not be looked up {how}. They are left out."
        )
        return f"{stage} {problem}"

    # --- 3. the answer

    def _hand_over(
        self, brainstorm: Brainstorm, names: CatalogNames, ideas: list[ForIdea], looked_up: list[LookedUp]
    ) -> dict[str, Any]:
        books, reserve = self._choose(
            lambda given: reply.choose(ideas, rereads=self.rereads, given=given), brainstorm, names, ideas
        )
        dropped = [came.dropped for came in looked_up]
        if not books and not self.critic_left_out:
            found_before = any(reply.found_something(one) for one in ideas) or any(
                fell["given_before"] for fell in dropped
            )
            self.missing.append(
                "Every book that was found this time was given to you by the search before this one."
                if found_before
                else "No book was found that may be offered."
            )
        asked_for, to_avoid = _two_lists(brainstorm, names)
        nearest = [near for one in ideas for near in (one.catalog.nearest if one.catalog else ())]
        self._tell_the_others(
            [*books, *reserve],
            nearest=nearest,
            tropes=[trope for idea in brainstorm.ideas for trope in idea.tropes],
            kinds=[idea.kind for idea in brainstorm.ideas],
            avoid=brainstorm.avoid,
        )
        return reply.answer(
            books=books,
            reserve=reserve,
            ideas=ideas,
            asked_for=asked_for,
            to_avoid=to_avoid,
            message=turn_context.get_reader_message() or "",
            left_out=reply.totals(ideas, dropped),
            missing=self.missing,
            unsettled=self.unsettled,
            critic_left_out=self.critic_left_out if self.with_critic else None,
        )

    def _choose(
        self, among: Among, reading: Brainstorm, names: CatalogNames, ideas: Sequence[ForIdea]
    ) -> tuple[list[Pick], list[Pick]]:
        """The books to present and those in reserve, noted as given."""
        if self.with_critic:
            among = self._as_the_critic_has_it(among, reading, names, ideas)
        chosen: list[list[Pick]] = []

        def choose(given: Sequence[reply.Given]) -> list[reply.Given]:
            chosen.extend(reply.shown(among(given), self.count))
            return [pick.given for some in chosen for pick in some]

        self.state.hand_over(choose)
        books, reserve = chosen
        picks = [*books, *reserve]
        self.record.books = {
            "presented": len(books),
            "in_reserve": len(reserve),
            "from_web_alone": sum(pick.find is not None and not pick.in_catalog_search for pick in picks),
            "new_to_us": sum(pick.new for pick in picks),
            "re_reads": sum(pick.book.re_read for pick in picks),
            "new_this_turn": self.state.new_books,
        }
        if self.with_scouts:
            outside = Counter(
                source
                for pick in picks
                if isinstance(pick.find, ScoutBook) and not pick.in_catalog_search
                for source in pick.find.sources
            )
            self.record.books["from_outside"] = {source: outside[source] for source in (WEB, HARDCOVER, OPEN_LIBRARY)}
        return books, reserve

    def _as_the_critic_has_it(
        self, among: Among, reading: Brainstorm, names: CatalogNames, ideas: Sequence[ForIdea]
    ) -> Among:
        """The books that ``among`` would hand over, checked and ranked. No lock is held while the Critic is asked: a
        second search at the same moment may hand over one of them meanwhile, and it is then passed over."""
        first, others = reply.shown(among(self.state.given()), max(self.count, critic.BOOKS_CHECKED - IN_RESERVE))
        picks = _with_wishes_not_shown([*first, *others], reading, names)
        if not picks:
            return among
        judgement = self._ask_the_critic(self._for_the_critic(picks, reading, names, ideas))
        self.record.critic = critic.counts(picks, judgement, ideas)
        if judgement is None:
            return lambda given: critic.unchecked(among(given))
        self.critic_left_out = Counter(critic.WHY_LEFT_OUT[why] for why in judgement.left_out.values())
        left = {pick.idea for pick in picks if pick.book.work_id not in judgement.left_out}
        if not left:  # only what is refused can leave nothing (`critic.judge`)
            self.missing.append(
                "Nothing is left: by the Critic's reading every book it was given has something the reader refuses."
                " Tell them so."
            )
        elif judgement.threw_out_all:
            self.missing.append(
                "The Critic wanted every book out. What it says the reader refuses stays out; the others are here,"
                " unchecked and in doubt: say so when you offer one."
            )
        for number in sorted({pick.idea for pick in picks if pick.idea} - left) if left else ():
            self.missing.append(f"The Critic left out every book it was given for idea {number}.")
        return lambda given: critic.in_order(picks, judgement, ideas, rereads=self.rereads, given=given)

    def _for_the_critic(
        self, picks: Sequence[Pick], reading: Brainstorm, names: CatalogNames, ideas: Sequence[ForIdea]
    ) -> CriticRequest:
        """What the Critic is told. Of a thing that is asked for AND refused it hears the refusal alone: that is held to
        until the Librarian, who is told of both, has decided (`_settle`)."""
        wishes, refusals = _two_lists(reading, names)
        meant = [entry.said for entry in refusals if plain_wish(entry.said) != entry.said]
        refused = [entry.said for entry in refusals if entry.said not in meant]
        kept = [entry for entry in wishes if not any(wishes_naming(limit, [entry.said]) for limit in refused)]
        may_be_next = self._start(lambda: self._read_unplaced(picks), "unplaced")
        TimeLeft(LIMITS.prepare, within=self.whole).wait(self._taste, may_be_next)
        taste = self._came(self._taste, "taste")
        if taste is None:
            self.missing.append(
                "What the reader rated low and marked Not for me could not be read: no book was held against it."
            )
        unplaced = self._came(may_be_next, "unplaced")
        if unplaced is None:
            self.missing.append(
                "What the reader has read of series that we have not linked could not be read: no book was left out as"
                " a later volume, and those it wanted out are unchecked."
            )
        # "Nothing but thrillers" names what it wishes for in other words than the tags'.
        shown = [entry.said for entry in [*kept, *(e for e in refusals if e.said in meant)] if _tags_tell(entry, names)]
        return CriticRequest(
            message=turn_context.get_reader_message() or self.request,
            reading=self.request,
            asked_for=[*(entry.said for entry in kept), *meant],
            refused=refused,
            ideas=ideas,
            books=picks,
            taste=taste,
            new_years=_years(self.today) if reading.recent else "",
            tags_tell=set(shown),
            may_be_next=unplaced,
        )

    def _read_unplaced(self, picks: Sequence[Pick]) -> Collection[UUID]:
        """The books that may be the reader's next volume for all we know (`CriticRequest.may_be_next`)."""
        with server.db_manager.get_session() as session:
            bound_load(session)
            books = [pick.book.work_id for pick in picks]
            return frozenset(unplaced_reads(session, user_id=self.user_id, work_ids=books))

    def _ask_the_critic(self, request: CriticRequest) -> critic.Judgement | None:
        """What counts of the Critic's answer; None, and a sentence for the Librarian, when there is none."""
        time_left = TimeLeft(LIMITS.critic)
        started = time.monotonic()
        late = time_left.seconds() < LIMITS.worth_asking  # nothing is left once the reader has gone (`TimeLeft`)
        if not late:
            self.state.at_step(critic.HELPER)
            try:
                answer = critic.ask_the_critic(request, seconds=time_left.seconds(), provider=self.state.provider)
                if answer.data is not None:
                    return critic.judge(answer.data, request)
                late = answer.detail == "TimeoutError"
            except Exception as error:  # noqa: BLE001 - the books are found and paid for: they are not lost with it
                logger.warning("the Critic's step failed (%s at %s)", type(error).__name__, server._raised_at(error))
            finally:
                self.record.seconds["critic"] = round(time.monotonic() - started, 2)
        self.record.missed("critic", late=late)
        self.missing.append(
            f"The Critic did not answer {'in time' if late else 'this time'}: nobody has held these books against what"
            " the reader asked for and refuses."
        )
        return None

    def _read_taste(self) -> critic.Taste:
        with server.db_manager.get_session() as session:
            bound_load(session)
            return critic.read_taste(session, self.user_id)

    def _tell_the_others(
        self,
        picks: Sequence[Pick],
        *,
        nearest: Sequence[FoundBook],
        tropes: Sequence[str],
        kinds: Sequence[str],
        avoid: Sequence[str],
    ) -> None:
        """The turn's found books, by which the Critic opens one by its title, and the brief (`CHAT_AGENT_BRIEF`)."""

        def row(book: FoundBook) -> dict[str, Any]:
            status = {"read_status": "reread" if book.re_read else "new", "last_read": book.last_read}
            return {"id": str(book.work_id), "title": book.title, "authors": list(book.authors), **status}

        offered = [row(pick.book) for pick in picks]
        turn_context.note_found([*offered, *map(row, nearest)])
        brief.note_found_books(tropes=tropes, kinds=kinds, avoid=avoid, books=offered)

    # --- without ideas

    def _without_ideas(
        self, reading: Brainstorm, names: CatalogNames, why: str, *, nobody_read_it: bool = False
    ) -> dict[str, Any]:
        """Today's search of the catalog, with the Librarian's words for what the reader wants. It needs no model of
        the provider but the one for the vectors. Its books are held against the rules of the search for ideas
        (`search.check_books`): what is refused, the series, the copies, and which book may be read again.

        Args:
            reading: What is known of the request without an idea: the refusals, and the wishes if they were read.
            names: The catalog's names.
            why: What to tell the Librarian about it.
            nobody_read_it: Whether the Analyst did not answer, so that no wish of this message is known.
        """
        self.missing.append(why)
        self.state.at_step("get_recommendation_candidates")
        came = self._start(lambda: self._search_plainly(reading, names), "plain", asks_a_model=True)
        # The wait of before ADR-147: this search asks no web, so the web's longer share is no reason to wait longer.
        TimeLeft(LIMITS.web_at_least + LIMITS.look_up, within=self.whole).wait(came)
        found = self._came(came, "catalog")
        if found is None:
            self.missing[-1] = "Neither ideas nor a search of our catalog came through. Nothing was found."
        checked = list((found or {}).values())
        books, reserve = self._choose(lambda given: self._from_today(checked, given), reading, names, [])
        if found is not None and not books and not self.critic_left_out:
            self.missing.append("No book was found that may be offered.")
        self._tell_the_others([*books, *reserve], nearest=[], tropes=[], kinds=[], avoid=reading.avoid)
        asked_for, to_avoid = _two_lists(reading, names)
        if books and nobody_read_it:
            self.missing.append(
                "Nobody has read what the reader asks for in this message: hold these books against it yourself."
            )
        return reply.answer(
            books=books,
            reserve=reserve,
            ideas=[],
            asked_for=asked_for,
            to_avoid=to_avoid,
            message=turn_context.get_reader_message() or "",
            left_out=Counter(why_not for why_not in checked if isinstance(why_not, str)),
            missing=self.missing,
            unsettled=self.unsettled,
            critic_left_out=self.critic_left_out if self.with_critic else None,
        )

    def _search_plainly(self, reading: Brainstorm, names: CatalogNames) -> dict[UUID, FoundBook | WhyNot]:
        """Today's candidates in their order, each a book that may be offered or why it may not."""
        wanted = self.request or turn_context.get_reader_message() or ""
        found = curate_candidates(
            [wanted], limit=2 * (self.count + IN_RESERVE), exclude_tropes=list(reading.avoid) or None
        )
        with server.db_manager.get_session() as session:
            bound_load(session)
            return check_books(
                session,
                user_id=self.user_id,
                work_ids=[UUID(str(row["id"])) for row in found.get("candidates") or ()],
                brainstorm=reading,
                names=names,
                today=self.today,
                reread_years=REREAD_YEARS_WHEN_ASKED if self.rereads else REREAD_YEARS,
            )

    def _from_today(self, checked: Sequence[FoundBook | WhyNot], given: Sequence[reply.Given]) -> list[Pick]:
        """The new books of today's search, then one at most to read again; those first when the reader asked for it."""
        taken = list(given)
        picks: list[Pick] = []
        for book in checked:
            if isinstance(book, FoundBook) and not any(Pick(book).given.same_as(other) for other in taken):
                taken.append(Pick(book).given)
                picks.append(Pick(book))
        new = [pick for pick in picks if not pick.book.re_read]
        again = [pick for pick in picks if pick.book.re_read]
        return [*again, *new] if self.rereads else [*new, *again[:1]]

    def _start(self, work: Callable[[], T], part: str, *, asks_a_model: bool = False) -> Future[T]:
        """Run a part beside this thread, or say at once that it is late when no time is left for it: also when
        the reader has gone."""
        if self.whole.is_up() or (asks_a_model and self.whole.seconds() < LIMITS.worth_asking):
            late: Future[T] = Future()
            late.set_exception(TimeoutError())
            return late
        return background.start(work, f"find-books-{part}")

    def _came(self, future: Future[T], part: str) -> T | None:
        """A part's result; None, and a note of it, when it is late or broke off."""
        error = future.exception() if future.done() else TimeoutError()
        if isinstance(error, TimeoutError):
            self.record.missed(part, late=True)
            return None
        if error is not None:
            logger.warning("a part of the search for books failed: %s (%s)", part, type(error).__name__)
            self.record.missed(part, late=False)
            return None
        return future.result()


# --- values -----------------------------------------------------------------------------------------------------------------


def _two_lists(brainstorm: Brainstorm, names: CatalogNames) -> tuple[list[ToCheck], list[ToCheck]]:
    """What was asked for and what is refused, each entry in the list it was written in. An entry's own ``refused``
    does not say which: it stands on "nothing but romance" too."""
    asked_for = read_request(brainstorm.asked_for, [], names.dictionary).to_check
    to_avoid = read_request([], brainstorm.avoid, names.dictionary).to_check
    new = [ToCheck("a new book", False, "all")] if brainstorm.recent else []
    return [*asked_for, *new], list(to_avoid)


def _with_wishes_not_shown(picks: Sequence[Pick], reading: Brainstorm, names: CatalogNames) -> list[Pick]:
    """The books, each with the wishes in other words ("nothing but thrillers") that its genres do not show among what is
    not known of it. The search does not read such a wish, so it notes none of them."""
    worded = {entry: plain_wish(entry) for entry in (*reading.asked_for, *reading.avoid) if plain_wish(entry) != entry}
    if not worded:
        return list(picks)
    readings = {entry: read_request([wish], [], names.dictionary) for entry, wish in worded.items()}

    def missing(book: FoundBook) -> tuple[str, ...]:
        tags = Tags(frozenset(book.genres))
        return tuple(entry for entry, wished in readings.items() if wished.not_known_of(tags))

    return [
        replace(pick, book=replace(pick.book, not_known=(*pick.book.not_known, *missing(pick.book)))) for pick in picks
    ]


def _tags_tell(entry: ToCheck, names: CatalogNames) -> bool:
    """Whether the catalog's names can tell all of a wish, read as the wish it is."""
    wish = plain_wish(entry.said)
    if wish == entry.said and not entry.refused:
        return entry.names_say == "all"
    return all(one.names_say == "all" for one in read_request([wish], [], names.dictionary).to_check)


@dataclass(frozen=True)
class _Ours:
    """The catalog's search, which the ideas' look-ups may ask about, and how long it is waited for."""

    answer: Future[CatalogAnswer]
    time_left: TimeLeft

    def do_not_meet(self, number: int, wait: TimeLeft) -> bool | None:
        """Whether the catalog's search found no good match for an idea, so that it may keep a second find (GH #414).

        It waits for the catalog's answer no longer than ``wait``: None when it is not there yet, so that the asking lane
        can give up meanwhile (`finds._OneIdea.second_lane`). Not there when the search stops waiting for it: one find,
        as before. Failed: no book of ours is offered, and the idea has only what the web named.
        """
        if not TimeLeft(self.time_left.seconds(), within=wait).wait(self.answer):
            return False if self.time_left.is_up() else None
        return self.answer.exception() is not None or not self.answer.result().ideas[number].good


def _scouts_in_all(ideas: Sequence[Mapping[str, Mapping[str, Any]]], looked_up: Sequence[LookedUp]) -> dict[str, Any]:
    """What each source that finds books did in the whole search (`Record.scouts`)."""
    kept = Counter(
        source
        for came in looked_up
        for one in ((came.kept, *came.also) if came.kept else ())
        if isinstance(one.find, ScoutBook)
        for source in one.find.sources
    )
    summary = {}
    for source in (WEB, HARDCOVER, OPEN_LIBRARY):
        did = [idea[source] for idea in ideas if source in idea]
        problems = Counter(entry.get("problem") for entry in did)
        summary[source] = {
            "asked": sum(bool(entry.get("asked")) for entry in did),
            "named": sum(entry.get("named", 0) for entry in did),
            "kept": kept[source],
            "seconds": max((entry.get("seconds", 0.0) for entry in did), default=0.0),
            **{problem: problems[problem] for problem in ("late", "failed", "not_asked") if problems[problem]},
        }
    return summary


def _timed(work: Callable[[], T], *, role: str) -> tuple[T, float, float]:
    """What a source answered, in how many seconds, and when (`time.monotonic`); its requests counted for ``role``
    (`core.request_tally`)."""
    started = time.monotonic()
    with request_tally.as_role(role):
        came = work()
    ended = time.monotonic()
    return came, round(ended - started, 2), ended


def _problem(problem: str) -> dict[str, str]:
    return {"problem": problem} if problem else {}


def _texts(value: Any) -> list[str]:
    """The texts of a model-supplied list, each once. A text alone is a list of one."""
    entries = [value] if isinstance(value, str) else value if isinstance(value, (list, tuple)) else ()
    return list(dict.fromkeys(entry.strip() for entry in entries if isinstance(entry, str) and entry.strip()))
