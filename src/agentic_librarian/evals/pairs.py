"""Ten pairs for the owner: two sets of suggestions for one request, side by side, without saying which is which.

After slice 1 of the agents' design (GH #347) the counts say whether the ideas reach further and still fit. Only a
person can say whether the books are any good. So ``librarian-eval pairs`` takes a comparison's two sides and shows
the owner, for one request at a time, the books each side presented: the reader's message, a portrait of the made-up
reader, and for every book its title, author, description and the Librarian's reason. The one question is "Which
set would you rather be offered?".

**What he is not told.** The page names the sets A and B, and which side is A changes from pair to pair. The key goes
to a file of its own, and nothing the page loads holds it. A reason can still give a side away ("new to us"), on
either side: nothing here rewrites what the Librarian said.

**How the pairs are chosen** (``choose_pairs``): made-up readers only; a case's first message, since after that the two
conversations differ; one pair a case; the readers in turn, open requests first; which of a side's repeats is shown is
drawn, so nobody picks the best. A case whose two sets hold the same books is left out: there is nothing to choose.
So are the cases of the first look (``ideas_look``), whose answers have been read. **A pair needs books on both sides,**
so a side that gives none is judged by the times it did: ``answers_without_books`` counts the others.

**Where things go.** ``<name>-answers.json`` holds what he chose, saved at each click, and ``<name>-key.json`` the pairs
and which side is A. Both are local, under ``~/.shelfwright-eval/pairs``. ``result`` reads them together. The answers
carry a digest of the key they were given for, and are never read against another.

The page itself is ``pairs_page.py``. This module opens no database and calls no model.
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import secrets
import threading
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import TYPE_CHECKING, Any

from agentic_librarian.evals.cases import IDEAS_LOOK_TAG, OPEN_REQUEST_TAG
from agentic_librarian.evals.constants import REAL_READERS
from agentic_librarian.evals.errors import EvalInputError
from agentic_librarian.evals.personas import Persona
from agentic_librarian.evals.review import _without_note

if TYPE_CHECKING:
    from agentic_librarian.evals.records import CaseRecord, Pick, StepRecord
    from agentic_librarian.evals.report import CaseResult, RepeatResult

PAIRS_DIR = Path.home() / ".shelfwright-eval" / "pairs"
PAIRS = 10
# The owner's mark for switching the ideas on (design, section 7).
WANTED = 6
CHOICES = ("A", "B", "same")
MAX_NOTE_CHARS = 1000
_BEST, _WORST = 5, 3


@dataclass(frozen=True)
class Book:
    """A book as the page shows it.

    Attributes:
        title: Its title.
        authors: Its authors.
        year: The year it came out; None when we do not know it.
        description: The catalog's description; empty when it has none.
        reason: What the Librarian said for it; empty when it said nothing.
        read_before: Whether the reader has read it before.
    """

    title: str
    authors: tuple[str, ...]
    year: int | None
    description: str
    reason: str
    read_before: bool


@dataclass(frozen=True)
class Portrait:
    """The made-up reader, as much as a choice needs."""

    description: str
    likes: tuple[str, ...]
    dislikes: tuple[str, ...]
    loved: tuple[str, ...]
    disliked_books: tuple[str, ...]


@dataclass(frozen=True)
class Pair:
    """One request and the two sets of books.

    Attributes:
        case_id: The case. For the key and the result, not for the page.
        reader: The made-up reader's key, likewise.
        message: What the reader wrote.
        portrait: Who they are.
        a: The books of set A.
        b: The books of set B.
        a_is: Which side of the comparison set A is, ``base`` or ``candidate``. Never on the page.
    """

    case_id: str
    reader: str
    message: str
    portrait: Portrait
    a: tuple[Book, ...]
    b: tuple[Book, ...]
    a_is: str = field(repr=False)


def portrait_of(persona: Persona) -> Portrait:
    """A made-up reader in a few lines: who they are, what they like, and the books that say it best."""
    rated = sorted((entry for entry in persona.history if entry.rating is not None), key=lambda entry: entry.days_ago)
    loved = [entry for entry in rated if (entry.rating or 0) >= 4]
    low = [entry for entry in rated if (entry.rating or 0) <= 2]
    return Portrait(
        description=" ".join(persona.description.split()),
        likes=tuple(persona.likes),
        dislikes=tuple(persona.dislikes),
        loved=tuple(f"{e.title} by {e.author}" for e in sorted(loved, key=lambda e: -(e.rating or 0))[:_BEST]),
        disliked_books=tuple(f"{e.title} by {e.author}" for e in low[:_WORST]),
    )


def _book(pick: Pick) -> Book:
    return Book(
        title=pick.title,
        authors=pick.authors,
        year=pick.year,
        description=" ".join((pick.description or "").split()),
        reason=" ".join(_without_note(pick.justification or "").split()),
        read_before=pick.reread_marked is True,
    )


def _shown_first(record: CaseRecord | None) -> StepRecord | None:
    """The case's first step when it is a message that was answered with books."""
    if record is None or not record.steps:
        return None
    first = record.steps[0]
    return first if first.kind == "message" and first.error is None and first.picks else None


def _may_be_shown(result: CaseResult) -> bool:
    return result.case.reader not in REAL_READERS and IDEAS_LOOK_TAG not in result.case.tags


def _by_case(side: Sequence[RepeatResult]) -> dict[str, list[tuple[Any, StepRecord]]]:
    found: dict[str, list[tuple[Any, StepRecord]]] = {}
    for repeat in side:
        for result in repeat.cases:
            step = _shown_first(result.record)
            if step is not None and _may_be_shown(result):
                found.setdefault(result.case.id, []).append((result.case, step))
    return found


def answers_without_books(side: Sequence[RepeatResult]) -> tuple[int, int]:
    """How many first answers of a side have no book, failed ones among them, of how many that could be shown."""
    answers = [_shown_first(r.record) is not None for repeat in side for r in repeat.cases if _may_be_shown(r)]
    return answers.count(False), len(answers)


def choose_pairs(
    base: Sequence[RepeatResult],
    candidate: Sequence[RepeatResult],
    personas: Mapping[str, Persona],
    n: int = PAIRS,
    seed: int = 0,
) -> list[Pair]:
    """Choose the pairs, and which side of each is set A. The same inputs and seed give the same pairs.

    Args:
        base: The base side's repeats, as read back.
        candidate: The candidate side's.
        personas: The made-up readers by key.
        n: How many pairs at most.
        seed: The seed of every draw.

    Raises:
        EvalInputError: If no request was answered with books on both sides.
    """
    rng = random.Random(seed)
    ours, theirs = _by_case(base), _by_case(candidate)
    drawn = {
        case_id: (rng.choice(ours[case_id]), rng.choice(theirs[case_id]))
        for case_id in sorted(ours.keys() & theirs.keys())
    }
    different = [
        case_id
        for case_id, ((_, b), (_, c)) in drawn.items()
        if {p.work_id for p in b.picks} != {p.work_id for p in c.picks} and drawn[case_id][0][0].reader in personas
    ]
    if not different:
        raise EvalInputError("no request of a made-up reader was answered with books on both sides: there is no pair")
    rng.shuffle(different)
    different.sort(key=lambda case_id: OPEN_REQUEST_TAG not in drawn[case_id][0][0].tags)
    chosen: list[str] = []
    readers: Counter[str] = Counter()
    while different and len(chosen) < n:
        # The reader seen least often is next; min keeps the drawn order on ties.
        case_id = min(different, key=lambda c: readers[drawn[c][0][0].reader])
        different.remove(case_id)
        chosen.append(case_id)
        readers[drawn[case_id][0][0].reader] += 1
    # Half and half, in a drawn order: a coin for each could put one side on the left nearly every time.
    sides = [("base", "candidate")[i % 2] for i in range(len(chosen))]
    rng.shuffle(sides)
    pairs = []
    for case_id, a_is in zip(chosen, sides, strict=True):
        (case, b), (_, c) = drawn[case_id]
        sets = {"base": tuple(map(_book, b.picks)), "candidate": tuple(map(_book, c.picks))}
        pairs.append(
            Pair(
                case_id=case_id,
                reader=case.reader,
                message=" ".join(_without_note(b.text).split()),
                portrait=portrait_of(personas[case.reader]),
                a=sets[a_is],
                b=sets["candidate" if a_is == "base" else "base"],
                a_is=a_is,
            )
        )
    return pairs


# --- the two files ------------------------------------------------------------------------------------------------


def _write(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    temporary.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(temporary, path)


class Answers:
    """What the owner chose, saved at each click. Holds nothing that says which set is which.

    Args:
        path: The file of the answers.
        pairs: How many pairs there are.
        key: The digest of the key they are given for (``write_key``).

    Raises:
        EvalInputError: If the file holds answers to other pairs.
    """

    def __init__(self, path: Path, pairs: int, key: str) -> None:
        self.path = path
        self._pairs = pairs
        self._key = key
        self._lock = threading.Lock()
        self._given: dict[str, dict[str, str]] = {}
        if path.exists():
            self._given = _answers_to(path, key)

    def given(self) -> dict[str, dict[str, str]]:
        """The answers so far, by the number of the pair from 1."""
        with self._lock:
            return {number: dict(answer) for number, answer in self._given.items()}

    def give(self, number: Any, choice: Any, note: Any, order: Any = 0) -> bool:
        """Save one answer, in the place of an earlier one to the same pair, unless that one was given later.

        Args:
            number: The pair, from 1.
            choice: ``A``, ``B`` or ``same``.
            note: What he wrote, if anything.
            order: Which save of the page it is. Saves are sent at each click and can arrive out of order.

        Returns:
            Whether it was saved; False for a save older than the one held.

        Raises:
            EvalInputError: If there is no such pair or no such choice. Nothing is saved then.
        """
        if not isinstance(number, int) or isinstance(number, bool) or not 1 <= number <= self._pairs:
            raise EvalInputError("there is no such pair")
        if choice not in CHOICES:
            raise EvalInputError(f"a choice is one of {', '.join(CHOICES)}")
        text = " ".join(note.split())[:MAX_NOTE_CHARS] if isinstance(note, str) else ""
        order = order if isinstance(order, int) and not isinstance(order, bool) else 0
        with self._lock:
            if order < int(self._given.get(str(number), {}).get("order", 0)):
                return False
            now = datetime.now(UTC).isoformat(timespec="seconds")
            given = {**self._given, str(number): {"choice": choice, "note": text, "at": now, "order": order}}
            _write(self.path, {"question": QUESTION, "key": self._key, "answers": given})
            self._given = given
            return True


QUESTION = "Which set would you rather be offered?"


def _answers_to(path: Path, key: str) -> dict[str, dict[str, str]]:
    held = json.loads(path.read_text(encoding="utf-8"))
    if held.get("key") != key:
        raise EvalInputError(
            f"{path.name} holds answers to other pairs than the key beside it now. Use another --name, or remove both files"
        )
    return held["answers"]


def digest_of(key_path: Path) -> str:
    """What the answers to a key's pairs are marked with."""
    return hashlib.sha256(key_path.read_bytes()).hexdigest()


def paths(name: str, directory: Path = PAIRS_DIR) -> tuple[Path, Path]:
    """The answers' file and the key's for a set of pairs."""
    return directory / f"{name}-answers.json", directory / f"{name}-key.json"


def write_key(path: Path, pairs: Sequence[Pair], about: Mapping[str, Any]) -> str:
    """Write the key, or take the one that is there, so that a page opened again shows the same pairs.

    Args:
        path: The key's file.
        pairs: The pairs chosen now.
        about: What they were made from (the runs, the seed), and what they leave out (``answers_without_books``).

    Returns:
        The key's digest, for ``Answers``.

    Raises:
        EvalInputError: If the file holds pairs made from something else: answers would then be read against
            the wrong key.
    """
    key = {"about": dict(about), "pairs": [asdict(pair) for pair in pairs]}
    key = json.loads(json.dumps(key))
    if path.exists():
        held = json.loads(path.read_text(encoding="utf-8"))
        if held != key:
            raise EvalInputError(
                f"{path.name} holds other pairs than these runs, seed and number give now. Use another --name, or"
                " remove that file and the answers beside it"
            )
    else:
        _write(path, key)
    return digest_of(path)


@dataclass(frozen=True)
class Result:
    """What the owner chose, read with the key.

    Attributes:
        pairs: How many pairs there are.
        candidate: How often he would rather be offered the candidate's set.
        base: How often the base's.
        same: How often he saw no difference.
        by_case: Per answered pair: the case, the reader and the side he chose (or ``same``), and his note.
        without_books: Per side, its answers without a book and all its answers, as the key has them.
    """

    pairs: int
    candidate: int
    base: int
    same: int
    by_case: tuple[tuple[str, str, str, str], ...]
    without_books: Mapping[str, Sequence[int]] = field(default_factory=dict)

    @property
    def open(self) -> int:
        """Pairs without an answer."""
        return self.pairs - self.candidate - self.base - self.same


def result(answers_path: Path, key_path: Path) -> Result:
    """Read the answers with the key.

    Raises:
        EvalInputError: If either file is missing, or the answers were given to other pairs.
    """
    for path in (key_path, answers_path):
        if not path.exists():
            raise EvalInputError(f"{path} does not exist: make the pairs and answer them first")
    key = json.loads(key_path.read_text(encoding="utf-8"))
    pairs = key["pairs"]
    given = _answers_to(answers_path, digest_of(key_path))
    rows = []
    for number, pair in enumerate(pairs, start=1):
        answer = given.get(str(number))
        if answer is None:
            continue
        other = "candidate" if pair["a_is"] == "base" else "base"
        side = {"A": pair["a_is"], "B": other, "same": "same"}[answer["choice"]]
        rows.append((pair["case_id"], pair["reader"], side, answer.get("note", "")))
    counts = Counter(side for _case, _reader, side, _note in rows)
    left_out = key["about"].get("answers_without_books") or {}
    return Result(len(pairs), counts["candidate"], counts["base"], counts["same"], tuple(rows), left_out)


def result_lines(found: Result) -> list[str]:
    """The result in words, for the terminal: made-up readers' cases only, so they may be named."""
    lines = [
        f"{found.pairs} pairs. He would rather be offered the new set in {found.candidate}, today's in {found.base};"
        f" no difference in {found.same}; {found.open} not answered.",
        f"The mark for switching it on is the new set in at least {WANTED} of {PAIRS}.",
    ]
    if found.without_books:
        (new, of_new), (old, of_old) = (found.without_books[side] for side in ("candidate", "base"))
        lines.append(
            f"Answers without a single book, which no pair can show: {new} of {of_new} of the new side's,"
            f" {old} of {of_old} of today's."
        )
    names = {"candidate": "the new set", "base": "today's", "same": "no difference"}
    for case_id, reader, side, note in found.by_case:
        lines.append(f"- {case_id} ({reader}): {names[side]}" + (f'. "{note}"' if note else ""))
    return lines


# --- the page on this machine ----------------------------------------------------------------------------------------


def serve(pairs: Sequence[Pair], answers: Answers, port: int = 0) -> tuple[ThreadingHTTPServer, str]:
    """Make a server for the page, on this machine only. The caller runs and closes it.

    Args:
        pairs: The pairs.
        answers: Where the answers go.
        port: The port; 0 takes a free one.

    Returns:
        The server and the page's address.
    """
    from agentic_librarian.evals.pairs_page import page

    # An address nobody can guess, asked for with every answer: another page open in the same browser can send
    # requests to this machine, and must not be able to answer for the owner.
    token = secrets.token_urlsafe(16)

    class Handler(BaseHTTPRequestHandler):
        def _send(self, status: int, body: str, kind: str) -> None:
            data = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", f"{kind}; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:
            if self.path != f"/{token}/":
                self._send(404, "There is nothing here. Use the address that the command printed.", "text/plain")
                return
            self._send(200, page(pairs, answers.given(), answers.path.name), "text/html")

        def do_POST(self) -> None:
            if self.path != f"/{token}/answer":
                self._send(404, "no such page", "text/plain")
                return
            try:
                length = min(int(self.headers.get("Content-Length") or 0), 20_000)
                sent = json.loads(self.rfile.read(length))
                answers.give(sent.get("pair"), sent.get("choice"), sent.get("note"), sent.get("order"))
            except (ValueError, AttributeError) as error:  # EvalInputError is a ValueError
                self._send(400, f"not saved: {type(error).__name__}", "text/plain")
                return
            except OSError as error:
                self._send(500, f"not saved: {type(error).__name__}", "text/plain")
                return
            self._send(200, "saved", "text/plain")

        def log_message(self, *_args: Any) -> None:
            """Nothing: the terminal shows the command's own lines."""

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    return server, f"http://127.0.0.1:{server.server_address[1]}/{token}/"
