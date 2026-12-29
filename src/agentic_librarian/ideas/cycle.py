"""The app's own search for books, run by code: ideas, the catalog, the web, one answer (GH #347, ADR-124).

`find_books` is the Librarian's one tool for finding books with `CHAT_IDEAS` on. The Librarian decides WHEN to look and
says what the reader means; everything after that is fixed:

1. **Ideas.** The Analyst thinks up three (`analyst`), from the reader's message, the Librarian's reading, the
   profile and the books offered before. A limit of the reader's that it dropped is put back.
2. **Side by side:** the catalog is searched for all three (`search`), and the web is asked for each of them
   (`web`), always: the owner's decision of 2026-12-28.
3. **What the web named is looked up** as soon as its idea's answer is there (`finds`), until one book may be offered.
4. **One answer** (`reply`): the books in order, a few in reserve, and what the app could not check.

**Time.** One limit for the whole, and a share of it for each part (`Limits`), so that a slow part cannot use up what
the next one needs. What is late is left out, and the answer says so.

**Failure.** Every part can fail by itself, and the others go on. Without ideas it is today's search of the
catalog with the Librarian's words. `find_books` never raises, but for a missing reader (ADR-048).

**The end of the turn.** When the reader goes away nothing new is started, and nothing is stored any more
(`core/background.py`). A request that has been sent is not taken back: it ends at its own limit, and is metered.

**Sessions.** None is open in a thread that asks a model, the web or a book source. The catalog's search has its own
thread and session, for a tenth of a second or so, while the web is asked in others.

No reader's text leaves this module but in the answer: the log line and the trace hold counts and seconds.
It imports no agent framework. Whoever runs the conversation runs the helpers (`TurnState.provider`).
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Sequence
from concurrent.futures import Future
from dataclasses import dataclass, field
from datetime import date
from itertools import islice
from typing import Any, TypeVar
from uuid import UUID

from agentic_librarian.agents.candidates import curate_candidates
from agentic_librarian.agents.loaded_cache import bound_load
from agentic_librarian.chat import brief
from agentic_librarian.core import background, turn_context
from agentic_librarian.core.background import TimeLeft
from agentic_librarian.core.user_context import get_required_user_id
from agentic_librarian.ideas import names as catalog_names
from agentic_librarian.ideas import reply
from agentic_librarian.ideas.analyst import IdeasRequest, think_up_ideas
from agentic_librarian.ideas.answer import Brainstorm, goes_far_enough
from agentic_librarian.ideas.finds import LookedUp, Reader, look_up_the_first
from agentic_librarian.ideas.names import NO_NAMES, CatalogNames
from agentic_librarian.ideas.phrases import ToCheck, own_names_show_what_is_refused, read_request, refusals_missing
from agentic_librarian.ideas.record import Record, publish
from agentic_librarian.ideas.reply import IN_RESERVE, ForIdea, Pick
from agentic_librarian.ideas.search import REREAD_YEARS, CatalogAnswer, FoundBook, search_for_ideas
from agentic_librarian.ideas.turn_state import MAX_CALLS, TurnState
from agentic_librarian.ideas.web import WebRequest, ask_the_web
from agentic_librarian.mcp import server
from agentic_librarian.pitches.service import reread_eligibility

logger = logging.getLogger(__name__)

T = TypeVar("T")

DEFAULT_COUNT = 3
MAX_COUNT = server.MAX_PICKS_PER_CALL
# When the reader asks for books to read again: the rule of every other search (`reread_eligibility`).
REREAD_YEARS_WHEN_ASKED = 2.0


@dataclass(frozen=True)
class Limits:
    """How long the parts may take, in seconds. Those that follow each other add up to the whole.

    Attributes:
        whole: One search, from the Librarian's call to its answer.
        prepare: The catalog's names and the reader's profile. The names are there but for the first turn of a
            process, which waits two seconds for them at most; the profile is a handful of short statements.
        analyst: The ideas. The small model took 1.8 s in the trial and never more than 2.3; this leaves room for a
            second try. A stronger model took 6.4 s and up to 9.3: a change of model needs a look here.
        catalog: The catalog's search, beside the web. It takes less than half a second.
        web: The web's answer for one idea. The chat's Explorer takes 1.9 s; room for a second try.
        look_up: Looking up what the web named for one idea. One look-up takes 3.4 s, and one in ten more than
            5.6 s, so a second is tried only after a quick no (a book the reader has read).
        turn: All searches of a turn together, so that a second one after a slow first is a short one.
    """

    whole: float = 25.0
    prepare: float = 3.0
    analyst: float = 7.0
    catalog: float = 8.0
    web: float = 8.0
    look_up: float = 7.0
    turn: float = 37.0


LIMITS = Limits()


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
        avoid: Everything they have said in this whole conversation that they do not want, one thing each
            ("romance", "gore").
        rereads: True only when they ask for books they have read before.

    Returns:
        books: present these, in this order. in_reserve: for a book that has to go. ideas: what each book was
        found for, with why it suits this reader. nothing_found: ideas without a book, with the nearest ones, which
        are no matches. asked_for and to_avoid: what the reader asked for and refused, and how much of it our tags
        can tell. left_out: how many books were left out, and why. missing: what did not work this time.
    """
    user_id = get_required_user_id()  # before try: an unset context must raise, not soft-fail (ADR-048)
    state = turn_context.search_state() or TurnState()
    limits = _texts(avoid)
    begun = state.begin(limits)
    if begun is None:
        return {"books": [], "missing": [f"Nothing was searched: {MAX_CALLS} searches in one reply is the most."]}
    number, limits = begun
    record = Record(number)
    try:
        step = _Search(
            user_id=user_id,
            state=state,
            request=request if isinstance(request, str) else "",
            count=min(server._as_limit(count, DEFAULT_COUNT) or DEFAULT_COUNT, MAX_COUNT),
            limits=limits,
            rereads=rereads is True,
            record=record,
            whole=TimeLeft(min(LIMITS.whole, LIMITS.turn - state.spent)),
        )
        return step.run()
    except Exception as error:  # noqa: BLE001 - the Librarian can still talk with the reader
        # The kind and the place, never the message: it can hold the reader's words.
        logger.warning("the search for books failed (%s at %s)", type(error).__name__, server._raised_at(error))
        record.failed.append("search")
        return {"books": [], "missing": ["The search for books did not work this time. Nothing was found."]}
    finally:
        record.reader_left = turn_context.is_turn_over()
        record.seconds["whole"] = record.elapsed()
        state.add_time(record.seconds["whole"])
        publish(record)


# --- the steps ----------------------------------------------------------------------------------------------------------


@dataclass
class _OnTheWeb:
    """What the web gave for one idea, filled in by its own thread. ``stage`` is what that thread came to."""

    stage: str = "web"
    named: int = 0
    seconds_web: float = 0.0
    seconds_look_up: float = 0.0
    problem: str = ""
    looked_up: LookedUp = field(default_factory=LookedUp)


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
    missing: list[str] = field(default_factory=list)
    today: date = field(default_factory=turn_context.get_today)

    def run(self) -> dict[str, Any]:
        """The steps in their order."""
        self.state.at_step("Analyst")
        names, profile = self._prepare()
        brainstorm = self._think_up_ideas(names, profile)
        if brainstorm is None:
            return self._without_ideas(names)
        self._note_ideas(brainstorm, profile)

        self.state.at_step("get_recommendation_candidates")
        self.state.at_step("Explorer")
        started = time.monotonic()
        catalog = self._start(lambda: self._search_catalog(brainstorm, names), "catalog")
        reader = Reader(self.user_id, self.today, brainstorm, names, self.state)
        on_the_web = [_OnTheWeb() for _ in brainstorm.ideas]
        asked = [
            self._start(lambda n=n, one=one: self._ask_the_web(n, one, reader), "web")
            for n, one in enumerate(on_the_web)
        ]
        for_the_catalog = TimeLeft(LIMITS.catalog, within=self.whole)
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
        answer = think_up_ideas(
            IdeasRequest(message or self.request, reading, profile, self.state.offered),
            names,
            seconds=TimeLeft(LIMITS.analyst, within=self.whole).seconds(),
            provider=self.state.provider,
        )
        self.record.seconds["analyst"] = round(time.monotonic() - started, 2)
        if answer.data is None:
            self.record.missed("analyst", late=answer.detail == "TimeoutError")
            return None
        # A refusal is a promise. The Analyst writes the two lists that everything after it goes by, and it can
        # drop one that was made earlier in the chat.
        dropped = refusals_missing(self.limits, answer.data.asked_for, answer.data.avoid)
        self.record.request["refusals_put_back"] = len(dropped)
        return answer.data.model_copy(update={"avoid": [*answer.data.avoid, *dropped]})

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

    def _ask_the_web(self, number: int, one: _OnTheWeb, reader: Reader) -> None:
        """One idea on the web, then its finds in the catalog."""
        brainstorm = reader.brainstorm
        idea = brainstorm.ideas[number]
        started = time.monotonic()
        answer = ask_the_web(
            WebRequest(
                idea=idea,
                asked_for=brainstorm.asked_for,
                avoid=brainstorm.avoid,
                recent=brainstorm.recent,
                offered=self.state.offered,
                today=self.today,
            ),
            seconds=TimeLeft(LIMITS.web, within=self.whole).seconds(),
            provider=self.state.provider,
        )
        one.seconds_web = round(time.monotonic() - started, 2)
        if answer.data is None:
            one.problem = "late" if answer.detail == "TimeoutError" else "failed"
            return
        one.named = len(answer.data.books)
        one.stage = "look_up"
        started = time.monotonic()
        # In a thread of its own, because a source that does not answer cannot be stopped, only left behind.
        time_left = TimeLeft(LIMITS.look_up, within=self.whole)
        looking = background.start(
            lambda: look_up_the_first(answer.data.books, idea, reader, time_left, one.looked_up), "find-books-look-up"
        )
        if not time_left.wait(looking):
            one.problem = "late"
        one.seconds_look_up = round(time.monotonic() - started, 2)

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
            ideas.append(ForIdea(number, idea, result, kept))
            looked_up.append(came)
            self.record.ideas[number - 1] |= {
                "good": result.good_count if result else None,
                "re_reads": len(result.re_reads) if result else None,
                "left_out": dict(result.left_out) if result else {},
                "unknown_tropes": len(result.unknown_tropes) if result else None,
                "web_named": one.named,
                "web_problem": problem,
                "looked_up": came.looked_up,
                "dropped": dict(came.dropped),
                "kept": None if kept is None else "new" if kept.new else "known",
            }
        self.record.seconds["web"] = max(one.seconds_web for one in on_the_web)
        self.record.seconds["look_up"] = max(one.seconds_look_up for one in on_the_web)
        return ideas, looked_up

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
        elif came.kept is None and (came.dropped["late"] or came.dropped["failed"]):
            stage, problem = one.stage, "late" if came.dropped["late"] else "failed"
        else:
            return None
        self.record.missed(f"{stage}_{number}", late=problem == "late")
        how = "in time" if problem == "late" else "this time"
        self.missing.append(
            f"For idea {number} the web did not answer {how}."
            if stage == "web"
            else f"For idea {number} the web named books that could not be looked up {how}. They are left out."
        )
        return f"{stage} {problem}"

    # --- 3. the answer

    def _hand_over(
        self, brainstorm: Brainstorm, names: CatalogNames, ideas: list[ForIdea], looked_up: list[LookedUp]
    ) -> dict[str, Any]:
        picks = self._choose(lambda given: reply.choose(ideas, rereads=self.rereads, given=given))
        books, reserve = picks[: self.count], picks[self.count :]
        asked_for, to_avoid = _two_lists(brainstorm, names)
        nearest = [near for one in ideas for near in (one.catalog.nearest if one.catalog else ())]
        self._tell_the_others(
            picks,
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
            left_out=reply.totals(ideas, [came.dropped for came in looked_up]),
            missing=self.missing,
        )

    def _choose(self, among: Callable[[Sequence[reply.Given]], Any]) -> list[Pick]:
        picks: list[Pick] = []

        def choose(given: Sequence[reply.Given]) -> list[reply.Given]:
            picks.extend(islice(among(given), self.count + IN_RESERVE))
            return [pick.given for pick in picks]

        self.state.hand_over(choose)
        self.record.books = {
            "presented": min(len(picks), self.count),
            "in_reserve": max(len(picks) - self.count, 0),
            "from_web_alone": sum(pick.find is not None and not pick.in_catalog_search for pick in picks),
            "new_to_us": sum(pick.new for pick in picks),
            "re_reads": sum(pick.book.re_read for pick in picks),
            "new_this_turn": self.state.new_books,
        }
        return picks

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

    def _without_ideas(self, names: CatalogNames) -> dict[str, Any]:
        """Today's search of the catalog, with the Librarian's words for what the reader wants. It needs no model of
        the provider that has just failed but the one for the vectors."""
        self.missing.append(
            "No ideas could be thought up: these books come from a plain search of our catalog, and the web was not"
            " asked."
        )
        self.state.at_step("get_recommendation_candidates")
        wanted = self.request or turn_context.get_reader_message() or ""
        limit = 2 * (self.count + IN_RESERVE)
        came = self._start(
            lambda: curate_candidates([wanted], limit=limit, exclude_tropes=list(self.limits) or None), "plain"
        )
        TimeLeft(LIMITS.web + LIMITS.look_up, within=self.whole).wait(came)
        found = self._came(came, "catalog")
        if found is None:
            self.missing[-1] = "Neither ideas nor a search of our catalog came through. Nothing was found."
        picks = self._choose(lambda given: self._from_today(found or {}, given))
        self._tell_the_others(picks, nearest=[], tropes=[], kinds=[], avoid=self.limits)
        return reply.answer(
            books=picks[: self.count],
            reserve=picks[self.count :],
            ideas=[],
            asked_for=[],
            to_avoid=read_request([], self.limits, names.dictionary).to_check,
            message=turn_context.get_reader_message() or "",
            left_out={},
            missing=self.missing,
        )

    def _from_today(self, found: dict, given: Sequence[reply.Given]) -> list[Pick]:
        """The books of today's search that keep to this one's rules: what a name shows to be refused is out, and one
        book at most is a re-read, finished five years ago, behind the new ones."""
        new: list[Pick] = []
        again: list[Pick] = []
        for row in found.get("candidates") or ():
            book = _as_found(row)
            pick = Pick(book)
            own = {name: UUID(int=n) for n, name in enumerate(book.tropes)}
            if any(pick.given.same_as(other) for other in given) or own_names_show_what_is_refused(
                [], self.limits, book.genres, [], own
            ):
                continue
            if not book.re_read:
                new.append(pick)
            elif book.last_read and (self.rereads or reread_eligibility(book.last_read, self.today)[1] >= REREAD_YEARS):
                again.append(pick)
        return [*again, *new] if self.rereads else [*new, *again[:1]]

    def _start(self, work: Callable[[], T], part: str) -> Future[T]:
        """Run a part beside this thread, or say at once that it is late when no time is left for it: also when
        the reader has gone."""
        if self.whole.is_up():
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


def _texts(value: Any) -> list[str]:
    """The texts of a model-supplied list, each once. A text alone is a list of one."""
    entries = [value] if isinstance(value, str) else value if isinstance(value, (list, tuple)) else ()
    return list(dict.fromkeys(entry.strip() for entry in entries if isinstance(entry, str) and entry.strip()))


def _as_found(row: dict) -> FoundBook:
    """A candidate of today's search in this one's terms."""
    last_read = row.get("last_read")
    return FoundBook(
        work_id=UUID(str(row["id"])),
        title=row.get("title") or "",
        authors=tuple(row.get("authors") or ()),
        genres=tuple(row.get("genres") or ()),
        description=row.get("description") or "",
        tropes=tuple(row.get("tropes") or ()),
        shares=(),
        of_kind=None,
        re_read=row.get("read_status") == "reread",
        last_read=date.fromisoformat(str(last_read)[:10]) if last_read else None,
        rating=row.get("rating"),
    )
