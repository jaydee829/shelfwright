"""The one place the evidence scout's steps are sequenced (GH #72, #82; ADR-078).

``scout_subject`` runs, for one work, author, narrator or audiobook edition:

    research (grounded, retried while the search does not fire)
    -> evidence gate
    -> classify the note CLASSIFY_RUNS times, merge by majority
    -> probe memory, compare with the research (the memory gate)
    -> if the gate passed, classify from memory the fields evidence left empty
    -> combine, with provenance

It touches no database: it takes the subject's names and returns what to store. The two
callers (``enrichment/style_scout.py`` for new books, ``etl/style_rescout.py`` for the
catalog) read the names in one short session, call this with NO session open, and store
the result through ``style_vocab/service.py`` in another short transaction.

Failures. A model call can fail in two ways that must be told apart:

* The provider is down, rate limiting, out of credit or refusing the key
  (``is_provider_outage``). Nothing learned from such a call says anything about the
  subject, so the whole scout is abandoned with ``ProviderOutageError``: no result may be
  stored as if the subject had been scouted. The re-scout tool stops its run on it.
* Anything else (an unparseable answer, a blocked response). A failed classify run is one
  run short of the majority; a failed probe closes the memory gate; a failed research call
  is a ``ScoutFailedError`` for this subject only.

Call counts are counted here, by phase, because budgets are enforced on them. A research
call that raised is counted as the attempts the scout's retry loop reports on the exception
(``research_attempts``), or as the worst case when it reports none, so a budget is never
undercounted. ``WORST_CASE_*`` is what a caller reserves before it starts a subject.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from typing import Protocol
from uuid import UUID

from agentic_librarian.style_vocab import memory, merge
from agentic_librarian.style_vocab.memory import GateVerdict, MemoryProbe
from agentic_librarian.style_vocab.merge import MergedStyle
from agentic_librarian.style_vocab.research import (
    NO_SOURCES,
    NO_VERDICT_LINE,
    NOT_VERIFIED,
    SEARCH_DID_NOT_FIRE,
    ResearchNote,
)
from agentic_librarian.style_vocab.scout import RESEARCH_RETRIES
from agentic_librarian.style_vocab.service import ScoutEvidence
from agentic_librarian.style_vocab.validation import KnownNames, validate_scout_output
from agentic_librarian.style_vocab.vocabulary import SEED_VOCABULARY, Entity, Vocabulary

RESEARCH = "research"
CLASSIFY = "classify"
PROBE = "probe"
MEMORY = "memory"
PHASES = (RESEARCH, CLASSIFY, PROBE, MEMORY)

# The most calls one subject can take: every research retry, every classify run, the probe
# and one memory classification.
WORST_CASE_GROUNDED_CALLS = RESEARCH_RETRIES + 1
WORST_CASE_CALLS = WORST_CASE_GROUNDED_CALLS + merge.CLASSIFY_RUNS + 2

# Verified research that still gave nothing to store (see the end of `scout_subject`).
TOO_FEW_CLASSIFY_RUNS = "too few classify runs parsed"
NO_TAGS_FROM_EVIDENCE = "evidence gave no tags"
# Every reason a scout can end with "not enough evidence" after research ran normally. A
# failure reason outside this set was written by `service.record_scout_failure`: the scout
# raised (provider outage, a failed research call). Only "search did not fire" and those
# are worth retrying soon; the rest wait for more reviews to exist.
EVIDENCE_SHORTFALLS = frozenset(
    {SEARCH_DID_NOT_FIRE, NO_VERDICT_LINE, NOT_VERIFIED, NO_SOURCES, TOO_FEW_CLASSIFY_RUNS, NO_TAGS_FROM_EVIDENCE}
)

# HTTP statuses that mean "the provider, not this subject": rate limit and quota (429),
# server errors, and a key that is missing, invalid, unpaid or not allowed (401, 403).
_OUTAGE_STATUS_CODES = frozenset({401, 403, 429, 500, 502, 503, 504})
# A 400 is normally about the request, except when it is about the key or the account.
_ACCOUNT_MARKERS = ("api key", "api_key", "billing", "credit", "quota", "permission")
_TRANSPORT_ERROR_NAMES = ("timeout", "connecterror", "connectionerror", "networkerror", "remoteprotocolerror")


class ProviderOutageError(RuntimeError):
    """The model provider failed in a way that says nothing about the subject. Nothing may
    be stored for it; a batch should stop rather than spend on the next subject."""


class ScoutFailedError(RuntimeError):
    """The research call for one subject failed for a reason that is not a provider outage."""


class TimeBudgetExceededError(RuntimeError):
    """The caller's deadline passed before the next model call could start."""


def is_provider_outage(error: BaseException) -> bool:
    """Whether an exception from a model call is the provider's failure, not the subject's.

    The SDK already retries 429 and 5xx with backoff (``llm_retry.RETRY_OPTIONS``), so one
    of those reaching here has outlasted five attempts.

    Args:
        error: The exception a model call raised.

    Returns:
        True for a rate limit, quota or credit exhaustion, a server error, a rejected key,
        or a timeout or connection failure.
    """
    if isinstance(error, ProviderOutageError):
        return True
    code = getattr(error, "code", None)
    if isinstance(code, int):
        if code in _OUTAGE_STATUS_CODES:
            return True
        if code == 400:
            text = f"{getattr(error, 'status', '')} {getattr(error, 'message', '')} {error}".lower()
            return any(marker in text for marker in _ACCOUNT_MARKERS)
        return False
    if isinstance(error, TimeoutError | ConnectionError):
        return True
    name = type(error).__name__.lower()
    return any(marker in name for marker in _TRANSPORT_ERROR_NAMES)


class VocabScout(Protocol):
    """The scout methods the pipeline calls (``EvidenceStyleScout``, or a fake)."""

    # ``before_retry`` runs before each extra research attempt; raising from it stops them.
    def research_work_style(
        self,
        title: str,
        authors: list[str],
        series: str | None = None,
        *,
        before_retry: Callable[[], None] | None = None,
    ) -> ResearchNote: ...

    def research_author_style(self, name: str, *, before_retry: Callable[[], None] | None = None) -> ResearchNote: ...

    def research_narrator_style(self, name: str, *, before_retry: Callable[[], None] | None = None) -> ResearchNote: ...

    def research_edition_style(
        self, title: str, authors: list[str], narrators: list[str], *, before_retry: Callable[[], None] | None = None
    ) -> ResearchNote: ...

    def classify_style_evidence(self, entity: Entity, note: ResearchNote) -> dict | None: ...

    def probe_style_memory(
        self, entity: Entity, title: str | None = None, authors: Sequence[str] = (), name: str | None = None
    ) -> MemoryProbe: ...

    def classify_style_from_memory(
        self, entity: Entity, subject: str, only: Sequence[str] | None = None
    ) -> dict | None: ...


@dataclass(frozen=True)
class Subject:
    """What is scouted, by the names the prompts need.

    Attributes:
        entity: The kind of subject.
        entity_id: Its id.
        title: The book's title (work, edition).
        authors: The book's authors (work, edition).
        name: The person's name (author, narrator).
        narrators: The recording's narrators (edition).
    """

    entity: Entity
    entity_id: UUID
    title: str | None = None
    authors: tuple[str, ...] = ()
    name: str | None = None
    narrators: tuple[str, ...] = ()

    @property
    def label(self) -> str:
        """A short name for logs and reports."""
        if self.entity in (Entity.AUTHOR, Entity.NARRATOR):
            return self.name or ""
        return f"{self.title} ({', '.join(self.authors) or 'unknown'})"

    @property
    def known_names(self) -> KnownNames:
        """Names a proposed tag may not contain."""
        people = (self.name,) if self.name else ()
        authors = self.authors or (people if self.entity is Entity.AUTHOR else ())
        narrators = self.narrators or (people if self.entity is Entity.NARRATOR else ())
        return KnownNames(title=self.title, authors=tuple(authors), narrators=tuple(narrators))


@dataclass
class CallCounts:
    """Model calls made, by phase. ``research`` calls are the grounded ones."""

    by_phase: dict[str, int] = field(default_factory=lambda: dict.fromkeys(PHASES, 0))
    search_queries: int = 0

    def add(self, phase: str, calls: int = 1) -> None:
        self.by_phase[phase] += calls

    @property
    def grounded(self) -> int:
        return self.by_phase[RESEARCH]

    @property
    def total(self) -> int:
        return sum(self.by_phase.values())

    def merge(self, other: CallCounts) -> None:
        for phase, calls in other.by_phase.items():
            self.by_phase[phase] += calls
        self.search_queries += other.search_queries


@dataclass
class ScoutResult:
    """What one subject's scout produced, ready for ``service.store_scout``.

    Attributes:
        subject: What was scouted.
        merged: The tags to store; None when there was not enough evidence.
        evidence: The research verdict and the memory gate.
        calls: Model calls made.
        classify_runs_parsed: How many classify runs returned a JSON object.
    """

    subject: Subject
    merged: MergedStyle | None
    evidence: ScoutEvidence
    calls: CallCounts
    classify_runs_parsed: int = 0


class Deadline:
    """A point in time after which no further model call may START."""

    def __init__(self, seconds: float | None, clock=time.monotonic):
        self._clock = clock
        self._at = None if seconds is None else clock() + seconds

    def expired(self) -> bool:
        return self._at is not None and self._clock() >= self._at

    def check(self) -> None:
        if self.expired():
            raise TimeBudgetExceededError("the style scout's time budget is spent")


NO_DEADLINE = Deadline(None)


def _research(scout: VocabScout, subject: Subject, deadline: Deadline) -> ResearchNote:
    retry = deadline.check
    if subject.entity is Entity.WORK:
        return scout.research_work_style(subject.title or "", list(subject.authors), before_retry=retry)
    if subject.entity is Entity.EDITION:
        return scout.research_edition_style(
            subject.title or "", list(subject.authors), list(subject.narrators), before_retry=retry
        )
    if subject.entity is Entity.AUTHOR:
        return scout.research_author_style(subject.name or "", before_retry=retry)
    return scout.research_narrator_style(subject.name or "", before_retry=retry)


def _guarded(call, calls: CallCounts, phase: str, deadline: Deadline):
    """Run one ungrounded call. Returns ``(value, failed)``; an outage is re-raised."""
    deadline.check()
    calls.add(phase)
    try:
        return call(), False
    except Exception as error:  # noqa: BLE001 - one failed call must not lose the others
        if is_provider_outage(error):
            raise ProviderOutageError(f"{phase} call failed: {type(error).__name__}: {error}") from error
        return None, True


def scout_subject(
    scout: VocabScout,
    subject: Subject,
    *,
    vocabulary: Vocabulary = SEED_VOCABULARY,
    deadline: Deadline = NO_DEADLINE,
    calls: CallCounts | None = None,
) -> ScoutResult:
    """Scout one subject. Makes model calls; touches no database.

    Args:
        scout: The scout (or a fake).
        subject: What to scout.
        vocabulary: Fields and tags to validate against.
        deadline: No model call starts after it.
        calls: A tally to add this subject's calls to as they are made, so a caller sees
            what was spent even when this raises. A fresh one is used when omitted.

    Returns:
        The result to store. ``merged`` is None when the evidence gate failed.

    Raises:
        ProviderOutageError: The provider failed; nothing may be stored for the subject.
        ScoutFailedError: The research call failed for another reason.
        TimeBudgetExceededError: The deadline passed between two calls.
    """
    calls = calls if calls is not None else CallCounts()
    entity = subject.entity
    deadline.check()
    try:
        note = _research(scout, subject, deadline)
    except Exception as error:
        attempts = getattr(error, "research_attempts", None)
        calls.add(RESEARCH, attempts if isinstance(attempts, int) and attempts > 0 else WORST_CASE_GROUNDED_CALLS)
        if isinstance(error, TimeBudgetExceededError):
            raise
        if is_provider_outage(error):
            raise ProviderOutageError(f"research call failed: {type(error).__name__}: {error}") from error
        raise ScoutFailedError(f"research call failed: {type(error).__name__}: {error}") from error
    calls.add(RESEARCH, max(1, note.attempts))
    calls.search_queries += len(note.search_queries or ())

    if not note.enough_evidence:
        # No evidence, no tags, and memory is not asked: there is nothing to check it against.
        return ScoutResult(subject, None, ScoutEvidence.from_note(note), calls)

    validations = []
    for _run in range(merge.CLASSIFY_RUNS):
        raw, failed = _guarded(lambda: scout.classify_style_evidence(entity, note), calls, CLASSIFY, deadline)
        if failed or not isinstance(raw, dict):
            continue
        validations.append(validate_scout_output(raw, entity, subject.known_names, vocabulary, merge.EVIDENCE))
    accepted, proposed = merge.merge_runs(validations, entity, vocabulary)

    probe, _failed = _guarded(
        lambda: scout.probe_style_memory(entity, subject.title, subject.authors, subject.name), calls, PROBE, deadline
    )
    gate: GateVerdict = memory.memory_gate(entity, probe, note, subject.narrators)

    from_memory = None
    if gate.passed:
        allowed = memory.memory_fields(entity, None, vocabulary)
        # Production asks memory only about what the evidence left empty, plus perspective,
        # where memory may add a grammatical person or a tense beside the evidence's tags.
        empty = [name for name in allowed if not accepted.get(name) or name == merge.PERSPECTIVE]
        if empty:
            line = memory.subject_line(entity, subject.title, subject.authors, subject.name, subject.narrators)
            raw, failed = _guarded(
                lambda: scout.classify_style_from_memory(entity, line, empty), calls, MEMORY, deadline
            )
            if not failed and isinstance(raw, dict):
                from_memory = validate_scout_output(raw, entity, subject.known_names, vocabulary, merge.MEMORY).accepted

    merged = merge.combine(accepted, proposed, from_memory, entity, vocabulary)
    evidence = ScoutEvidence.from_note(note, gate)
    if not any(merged.tags.values()):
        # Verified research that yields no tag at all (the note said nothing usable, or too
        # few classify runs parsed). Stored as "tagged" it would switch readers to an empty
        # tag set; it is "not enough evidence" instead, and comes round again as thin.
        reason = TOO_FEW_CLASSIFY_RUNS if len(validations) < merge.MAJORITY_THRESHOLD else NO_TAGS_FROM_EVIDENCE
        return ScoutResult(subject, None, replace(evidence, shortfall=reason), calls, len(validations))
    return ScoutResult(subject, merged, evidence, calls, len(validations))
