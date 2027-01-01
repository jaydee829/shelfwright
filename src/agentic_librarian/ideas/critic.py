"""The Critic: every set of books is checked and ranked before the Librarian gets it (GH #360, ADR-130).

One model call without tools (`agents/helpers.py`), made by `ideas/cycle.py` with `CHAT_CYCLE_CRITIC` on. The model is
given every book of the search that may be offered, with its idea and what is known of it, and everything the reader
asked for and refused. It says of each book whether to leave it out and why, ranks those it keeps, and gives the
reader a sentence on each.

**A small model answers, so code reads the answer** (`judge`). Code can check little of any reason: that a book has what
an entry names is the model's word alone. What it does check is whether a reason could be true at all:

- ``refused`` and ``not_asked`` have to name an entry of the list they mean (`_named`). A wish with a "no" in it ("a
  thriller with no romance") refuses something as well. A wish that our own tags show in full cannot be missing;
- ``disliked_kind`` counts only where the reader's own ratings speak against the book, which code has worked out
  (`reader_profile.record`);
- ``later_volume`` only where we do not know the book's place in a series (where we do, code has checked it), and not
  where it may be the reader's next: they have finished a book by its author that we have linked to no series;
- ``not_the_idea`` only for a book that was found for an idea.

A reason that does not count, and any word that is no reason, leaves the book in. **Unchecked,** and so marked for the
Librarian, is a book that the answer does not judge, and one that it wanted out for the lists without an entry that
counts: that is no book that was held against them. Those stand in code's order behind the judged ones of their idea.
An unknown book is passed over.

**An answer that throws out EVERY book** is probably wrong, but a refusal is a promise (the owner): what is ``refused``
stays out, even if none is left, and the others come back unchecked.

**The Critic ranks and code keeps the spread** (`in_order`): the best kept book of each idea in turn, by the same
rule as without it (`reply.spread`). So its ranking counts within an idea alone, and three safe books cannot crowd out a
stretch.

The text does not say whether a book is ours or the web's: that is no fault, so it is no fact. (The model can guess it: a
new book is not analysed yet, and comes with what the web's pages say.)
Everything a reader, a model or the web wrote is put on one line without the characters our own lines are made of.
"""

from __future__ import annotations

import logging
import os
import re
from collections import Counter
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Literal, NamedTuple, get_args
from uuid import UUID

from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from agentic_librarian.agents.helpers import HelperAnswer, HelperRequest, Run, ask
from agentic_librarian.agents.prompts import CHAT_PROMPTS
from agentic_librarian.chat.thread_note import clean_field
from agentic_librarian.core import claude_models, ideas_models
from agentic_librarian.ideas import reply
from agentic_librarian.ideas.analyst import MAX_MESSAGE_CHARS, MAX_READING_CHARS, _quoted
from agentic_librarian.ideas.phrases import holds_a_refusal, plain_wish, refused_thing, wishes_naming
from agentic_librarian.ideas.reply import ForIdea, Pick
from agentic_librarian.ideas.scouts import said_by
from agentic_librarian.ideas.search import FoundBook
from agentic_librarian.ideas.turn_state import Given
from agentic_librarian.pitches import service as pitches
from agentic_librarian.reader_profile.ranking import RankedItem
from agentic_librarian.reader_profile.reads import load_inputs
from agentic_librarian.reader_profile.record import ReaderRecord

logger = logging.getLogger(__name__)

HELPER = "Critic"
PROMPT = "critic_ideas"
# As the Analyst's (`ideas/analyst.py`): a setting and a default for each provider. CRITIC_MODEL names the model of
# today's Critic and does not apply.
# The setting and its default live in `core.ideas_models.GEMINI`: change the default there, not here.
MODELS = {"gemini": ideas_models.GEMINI["critic"]}
# On Claude (eval only, GH #190) the model of the role whose job this is, by the route's one rule
# (`core.claude_models.model_of`): `CRITIC_MODEL`, else `CLAUDE_DEFAULT_MODEL`, else Haiku 5.5. ADK's Critic is
# built but not called when this helper runs in its place (CHAT_CYCLE_CRITIC).
CLAUDE = "claude"
CLAUDE_ROLE = "critic"

Reason = Literal["refused", "not_asked", "disliked_kind", "later_volume", "not_the_idea"]
REASONS: tuple[Reason, ...] = get_args(Reason)
KEEP = "no"
# For the Librarian, beside the reasons for which code left books out.
WHY_LEFT_OUT: Mapping[Reason, str] = {
    "refused": "the Critic: has something they want to avoid",
    "not_asked": "the Critic: is not what they asked for",
    "disliked_kind": "the Critic: is a kind they have rated low",
    "later_volume": "the Critic: is a later volume, and we do not know how far they are",
    "not_the_idea": "the Critic: does not show to be the book its idea describes",
}

# How many books it is given at least, where there are so many: more than the answer holds, so that a good one can take
# the place of one that is left out. The web's finds are always among them (`reply.shown`).
BOOKS_CHECKED = 10
NOT_FOR_ME_LISTED = 10
_MAX_ENTRY_CHARS = 200
_MAX_SENTENCE_CHARS = 300
# How `FoundBook.not_known` says that a book's genres do not tell a novel from a true story.
_TRUTH_NOT_KNOWN = ("a novel", "a true story")
# Reasons whose overruling says that nobody held the book against what the Critic had in mind.
_UNCHECKED_WHEN_OVERRULED = ("refused", "not_asked")
_WEB_ADDRESS = re.compile(r"https?:|www\.|\w\.[a-z]{2,}\b", re.IGNORECASE)


class Judged(BaseModel):
    """What the Critic says of one book. ``leave_out`` is plain text here: a word that is not on the list must cost
    that one verdict, not the whole answer."""

    book: str = Field(description="Its number, such as B1.")
    check: str = Field(description="At most twelve words: what its facts show of ASKED FOR, of REFUSED, of its idea.")
    leave_out: str = Field(
        json_schema_extra={"enum": [KEEP, *REASONS]}, description="no, or the one reason to leave it out."
    )
    entry: str = Field(description="For refused and not_asked the number of the entry, such as R1. Otherwise empty.")
    why_it_suits: str = Field(description="One sentence to the reader on a book you keep. Otherwise empty.")


class Verdicts(BaseModel):
    """The Critic's answer: every book judged, then the kept ones ranked."""

    books: list[Judged] = Field(description="Every book, in the order given.")
    best_first: list[str] = Field(description="The numbers of the books you keep, the best for this reader first.")


class Taste(NamedTuple):
    """What the reader's own record says.

    Attributes:
        record: Their likes and dislikes by their ratings.
        not_for_me: (title, genres) of the books they marked "Not for me", newest first. No reason: none is stored.
    """

    record: ReaderRecord
    not_for_me: Sequence[tuple[str, Sequence[str]]] = ()


def read_taste(session: Session, user_id: UUID) -> Taste:
    """The reader's likes, dislikes and "Not for me". Read-only: the profile's statements and one more."""
    record = ReaderRecord(load_inputs(session, user_id))
    rows = session.execute(pitches.dismissed_books_select(user_id, NOT_FOR_ME_LISTED))
    return Taste(record, [(title, tuple(genres or ())) for title, genres in rows])


@dataclass(frozen=True)
class CriticRequest:
    """What the Critic is told of one search.

    Attributes:
        message: The reader's own message.
        reading: What the Librarian says they mean.
        asked_for: Everything they asked for, each entry whole.
        refused: Everything they refused.
        ideas: The ideas, or none when the books come from a plain search.
        books: The books, in code's order.
        taste: Their record; None when it could not be read.
        new_years: The years a new book is from, when new ones were asked for.
        tags_tell: The wishes that our tags can tell in full (`ToCheck.names_say`).
        may_be_next: The books by whose author the reader has finished one that we have linked to no series. None: that
            could not be read, so no book may be left out as a later volume.
    """

    message: str = field(repr=False)
    reading: str = field(default="", repr=False)
    asked_for: Sequence[str] = field(default=(), repr=False)
    refused: Sequence[str] = field(default=(), repr=False)
    ideas: Sequence[ForIdea] = field(default=(), repr=False)
    books: Sequence[Pick] = field(default=(), repr=False)
    taste: Taste | None = field(default=None, repr=False)
    new_years: str = ""
    tags_tell: Collection[str] = field(default=(), repr=False)
    may_be_next: Collection[UUID] | None = field(default=(), repr=False)

    def numbered(self) -> dict[str, Pick]:
        """The books by their numbers, in the order they are told: idea by idea."""
        by_idea = sorted(self.books, key=lambda pick: pick.idea or 0)
        return {f"B{n}": pick for n, pick in enumerate(by_idea, start=1)}

    def against(self, pick: Pick) -> tuple[RankedItem, ...]:
        """The kinds for which a book may be left out as disliked. Not a kind that the reader asks for now, and not a
        book that they have read: only one they did not rate low is offered again."""
        if self.taste is None or pick.book.re_read:
            return ()
        wishes = [plain_wish(wish) for wish in self.asked_for]
        return tuple(k for k in self.taste.record.against(pick.book.genres) if not wishes_naming(k.name, wishes))

    def shown_by_tags(self, wish: str, pick: Pick) -> bool:
        """Whether our own tags show a book to have what a wish names. A tag that is not there shows no "no"."""
        in_doubt = {wish, *_TRUTH_NOT_KNOWN}.intersection(pick.book.not_known)
        return wish in self.tags_tell and not in_doubt and not holds_a_refusal(wish)


# --- what it is told -----------------------------------------------------------------------------------------------------


def request_text(request: CriticRequest) -> str:
    """The text for one search, in a fixed order: the request, the reader, then the books by idea."""
    parts = [f"READER'S MESSAGE\n{_quoted(request.message, MAX_MESSAGE_CHARS) or '(none)'}"]
    if reading := _quoted(request.reading, MAX_READING_CHARS):
        parts.append(f"HOW THE LIBRARIAN UNDERSTANDS IT\n{reading}")
    asked_for = _entries("ASKED FOR", "A", request.asked_for, "Nothing in particular.")
    parts.append(asked_for + (f"\n(A new book: first published in {request.new_years}.)" if request.new_years else ""))
    parts.append(_entries("REFUSED", "R", request.refused, "Nothing."))
    parts.append(_taste(request.taste))
    numbered = request.numbered()
    ideas = {one.number: one.idea for one in request.ideas}
    for number in dict.fromkeys(pick.idea for pick in numbered.values()):
        lines = ["BOOKS FROM A PLAIN SEARCH, for no idea in particular"]
        if number is not None:
            idea = ideas[number]
            lines = [
                f"IDEA {number} ({idea.reach}): {clean_field(idea.kind)}. {clean_field(idea.book_like, 300)}",
                f"Story elements: {_listed(idea.tropes)}. Why for this reader: {clean_field(idea.why, 300)}",
            ]
        for label, pick in numbered.items():
            if pick.idea == number:
                lines += _book(label, pick, request.against(pick))
        parts.append("\n".join(lines))
    return "\n\n".join(parts)


def _entries(heading: str, letter: str, entries: Sequence[str], none: str) -> str:
    lines = [f"{letter}{n}. {clean_field(entry, _MAX_ENTRY_CHARS)}" for n, entry in enumerate(entries, start=1)]
    return "\n".join([heading, *(lines or [none])])


def _taste(taste: Taste | None) -> str:
    if taste is None:
        return "WHAT THEIR RATINGS SAY\nThey could not be read this time."
    record = taste.record
    lines = [
        f"{label}: {_listed(names)}"
        for label, names in (("Mostly liked", record.liked), ("Read and did not enjoy", record.disliked))
        if names
    ]
    text = "\n".join(["WHAT THEIR RATINGS SAY", *(lines or ["Too little to tell."])])
    if taste.not_for_me:
        turned_down = [f'- "{clean_field(title)}" ({_listed(genres[:3])})' for title, genres in taste.not_for_me]
        text += "\n\n" + "\n".join(['MARKED "NOT FOR ME"', *turned_down])
    return text


def _book(label: str, pick: Pick, against: Sequence[RankedItem]) -> list[str]:
    """What is known of a book, and what is not."""
    book = pick.book
    year = f", {book.year}" if book.year else ", year not known"
    lines = [
        f'{label}. "{clean_field(book.title)}" by {_listed(book.authors) or "unknown author"}{year}.'
        f" Genres: {_listed(book.genres[: reply._MAX_GENRES]) or 'not known'}",
        f"Series: {_series(book)}",
        f"Description: {clean_field(reply._cut(book.description, reply._MAX_DESCRIPTION_CHARS), 400) or 'none'}",
        f"Story elements, by our own analysis: {_listed(book.tropes) or 'not analysed yet'}",
    ]
    if pick.find:
        lines.append(f"{said_by(pick.find)}: {clean_field(pick.find.pages_say, reply._MAX_PAGES_CHARS)}")
    if book.re_read:
        lines.append(f"The reader has read it before: {reply._read_before(book)}")
    if book.not_known:
        lines.append(f"Not known of it: {_listed(book.not_known)}")
    if against:
        counts = [f"{clean_field(k.name)} ({k.books} read, {k.rated_low} rated low, {k.liked} liked)" for k in against]
        lines.append(f"MAY BE LEFT OUT as disliked_kind: {', '.join(counts)}")
    return lines


def _series(book: FoundBook) -> str:
    """Its place in a series. "Not known to us" is what the instruction bids it look for."""
    if _place_known(book):
        return reply._series(book)
    return f"{reply._series(book)}, volume not known to us" if book.place else "not known to us"


def _place_known(book: FoundBook) -> bool:
    """Whether we know which volume it is. Then code has checked it (`series.place.refusing`)."""
    return book.place is not None and book.place.position is not None


def _listed(names: Collection[str]) -> str:
    return ", ".join(clean_field(name) for name in names)


# --- the call ------------------------------------------------------------------------------------------------------------


def model_name(provider: str) -> str | None:
    """The Critic's model at a provider, read at every call. None: no model has been chosen for that provider."""
    if provider == CLAUDE:
        return claude_models.model_of(CLAUDE_ROLE, os.environ)
    if provider not in MODELS:
        return None
    return ideas_models.gemini_model_of("critic", os.environ)


def ask_the_critic(
    request: CriticRequest, *, seconds: float, provider: str = "gemini", run: Run | None = None
) -> HelperAnswer[Verdicts]:
    """Ask the Critic about the books of one search. One model call.

    Args:
        request: What it is told.
        seconds: How long it may take.
        provider: Who answers: the provider of the conversation.
        run: A provider's function in place of the registered one.

    Returns:
        Its answer as it gave it (`judge` reads it), or a problem to carry on without.
    """
    model = model_name(provider)
    if model is None:
        return HelperAnswer(problem="failed", detail=f"no model for provider {provider!r}")
    try:
        # Gemini's alone: on Claude the Gemini settings are not read, as CRITIC_IDEAS_MODEL is not (ADR-153).
        thinking = ideas_models.thinking_level_of("critic", os.environ) if provider == "gemini" else None
    except ValueError as error:
        # No request with a value nobody checked: the books come back unchecked, and the log says why.
        logger.error("%s", error)
        return HelperAnswer(problem="failed", detail=f"{ideas_models.CRITIC_THINKING_SETTING} refused")
    question = HelperRequest(
        helper=HELPER,
        model=model,
        instructions=CHAT_PROMPTS.load(PROMPT).render(),
        text=request_text(request),
        answer=Verdicts,
        timeout_seconds=seconds,
        thinking_level=thinking,
    )
    return ask(question, provider=provider, run=run)


# --- what counts of its answer -------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Judgement:
    """What counts of the Critic's answer, by book.

    Attributes:
        left_out: The books that are out, each with its reason.
        places: The judged books that are kept, by their place in the ranking.
        says: Its sentence for the reader, of those that have one.
        overruled: How often it wanted to leave a book out for a reason that does not count.
        threw_out_all: Whether it wanted every book out. Then only what is refused counts.
        not_judged: The books its answer did not judge. They are unchecked for that, and not for a reason that did
            not count.
    """

    left_out: Mapping[UUID, Reason] = field(default_factory=dict)
    places: Mapping[UUID, int] = field(default_factory=dict)
    says: Mapping[UUID, str] = field(default_factory=dict, repr=False)
    overruled: int = 0
    threw_out_all: bool = False
    not_judged: int = 0


def judge(answer: Verdicts, request: CriticRequest) -> Judgement:
    """Read the Critic's answer by the rules of this module.

    Args:
        answer: What it answered.
        request: What it was asked.
    """
    books = request.numbered()
    wishes = {f"A{n}": wish for n, wish in enumerate(request.asked_for, start=1)}
    refusals = {f"R{n}": entry for n, entry in enumerate(request.refused, start=1)}
    refusals |= {label: wish for label, wish in wishes.items() if holds_a_refusal(wish)}

    def holds(one: Judged, reason: str, pick: Pick) -> bool:
        if reason == "refused":
            return _named(one.entry, refusals, "R")
        if reason == "not_asked":
            missing = {label: wish for label, wish in wishes.items() if not request.shown_by_tags(wish, pick)}
            return _named(one.entry, missing, "A")
        if reason == "disliked_kind":
            return bool(request.against(pick))
        if reason == "later_volume":
            if request.may_be_next is None:
                return False
            may_be_next = pick.book.re_read or pick.book.work_id in request.may_be_next
            return not may_be_next and not _place_known(pick.book)
        return pick.idea is not None

    judged: dict[str, Judged] = {}
    for one in answer.books:
        if _label(one.book) in books:
            judged.setdefault(_label(one.book), one)  # its first word on a book counts
    words = {label: one.leave_out.strip().lower() for label, one in judged.items()}
    wants_out = {label: word for label, word in words.items() if word in REASONS}
    out = {label: reason for label, reason in wants_out.items() if holds(judged[label], reason, books[label])}
    threw_out_all = len(wants_out) == len(books)
    if threw_out_all:
        out = {label: reason for label, reason in out.items() if reason == "refused"}
    unchecked_if_overruled = {*_UNCHECKED_WHEN_OVERRULED, *(["later_volume"] if request.may_be_next is None else [])}
    no_check = {label for label, reason in wants_out.items() if threw_out_all or reason in unchecked_if_overruled}
    no_check -= out.keys()
    kept = [label for label in judged if label not in out and label not in no_check]
    ranked = [label for label in dict.fromkeys(map(_label, answer.best_first)) if label in kept]
    ranked += [label for label in kept if label not in ranked]
    ids = {label: pick.book.work_id for label, pick in books.items()}
    said = {label: clean_field(judged[label].why_it_suits, _MAX_SENTENCE_CHARS) for label in ranked}
    return Judgement(
        left_out={ids[label]: reason for label, reason in out.items()},
        places={ids[label]: place for place, label in enumerate(ranked)},
        says={
            ids[label]: sentence for label, sentence in said.items() if sentence and not _WEB_ADDRESS.search(sentence)
        },
        overruled=sum(word != KEEP and label not in out for label, word in words.items()),
        threw_out_all=threw_out_all,
        not_judged=len(books) - len(judged),
    )


def _label(text: str) -> str:
    return text.strip().rstrip(".").upper()


def _named(said: str, entries: Mapping[str, str], letter: str) -> bool:
    """Whether what the model wrote names one of these entries: any number in it with its letter ("R1, R2", "R1:
    romance"); without one an entry's own words, or numbers alone, which mean the list of the reason."""
    if labels := re.findall(r"\b([AR])\s?(\d+)\b", said.upper()):
        return any(f"{list_}{number}" in entries for list_, number in labels)
    if re.fullmatch(r"\W*\d+(?:\W+\d+)*\W*", said):
        return any(f"{letter}{number}" in entries for number in re.findall(r"\d+", said))
    return bool(said.strip()) and refused_thing(said) in map(refused_thing, entries.values())


def in_order(
    picks: Sequence[Pick],
    judgement: Judgement,
    ideas: Sequence[ForIdea],
    *,
    rereads: bool,
    given: Sequence[Given],
) -> Iterator[Pick]:
    """The kept books in the order they are offered.

    Args:
        picks: The books that the Critic was asked about, in code's order.
        judgement: What counts of its answer.
        ideas: The ideas; empty for a plain search.
        rereads: Whether the reader asked for books they have read.
        given: The books the Librarian has been given before in this turn.
    """
    kept = _ranked(picks, judgement)
    numbers = [one.number for one in ideas] or [None]
    new = {n: [pick for pick in kept if pick.idea == n and not pick.book.re_read] for n in numbers}
    again = {n: [pick for pick in kept if pick.idea == n and pick.book.re_read] for n in numbers}
    return reply.spread(ideas, new, again, rereads=rereads, given=given)


def unchecked(picks: Iterable[Pick]) -> list[Pick]:
    """The same books, when the Critic gave no answer."""
    return [replace(pick, unchecked=True) for pick in picks]


def _ranked(picks: Sequence[Pick], judgement: Judgement) -> list[Pick]:
    """The kept books: the judged ones as ranked, then the others in code's order."""
    kept = [
        replace(
            pick,
            why_it_suits=judgement.says.get(pick.book.work_id, ""),
            unchecked=pick.book.work_id not in judgement.places,
        )
        for pick in picks
        if pick.book.work_id not in judgement.left_out
    ]
    return sorted(kept, key=lambda pick: judgement.places.get(pick.book.work_id, len(picks)))


def counts(picks: Sequence[Pick], judgement: Judgement | None, ideas: Sequence[ForIdea]) -> dict[str, object]:
    """What the Critic did, for the search's record. Counts alone.

    ``overruled`` are the reasons that did not count, ``threw_out_all`` that it wanted every book out, ``moved`` the kept
    books that stand elsewhere within their idea than in code's order. That it leaves out what the web found, or the
    stretch, is counted by itself: those are the books that a cautious Critic would lose first. For the eval (ADR-133):
    ``not_judged`` are the unchecked books that its answer did not judge, and ``finds_left_out`` the books found
    outside the catalog search or by it as well that it left out, so that a find it left out is not taken for one that
    was paid for and never told.
    """
    if judgement is None:
        return {"books": len(picks), "kept": 0, "unchecked": len(picks)}
    out = [pick for pick in picks if pick.book.work_id in judgement.left_out]
    kept = [pick for pick in picks if pick.book.work_id not in judgement.left_out]
    before = sorted(kept, key=lambda pick: pick.idea or 0)
    after = sorted(_ranked(picks, judgement), key=lambda pick: pick.idea or 0)
    stretches = {one.number for one in ideas if one.idea.reach == "stretch"}
    return {
        "books": len(picks),
        "kept": len(judgement.places),
        "unchecked": len(kept) - len(judgement.places),
        "left_out": dict(Counter(judgement.left_out.values())),
        "web_left_out": sum(not pick.in_catalog_search for pick in out),
        "stretch_left_out": sum(pick.idea in stretches for pick in out),
        "overruled": judgement.overruled,
        "threw_out_all": judgement.threw_out_all,
        "moved": sum(a.book.work_id != b.book.work_id for a, b in zip(before, after, strict=True)),
        "not_judged": judgement.not_judged,
        "finds_left_out": sum(pick.find is not None for pick in out),
    }
