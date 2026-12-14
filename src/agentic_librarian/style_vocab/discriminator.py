"""The discriminator: decides a ``proposed`` style tag (GH #72, ADR-085; spec "Stage two").

For one proposal it makes two model calls and touches no database:

1. Research, GROUNDED (``prompt_files/discriminator_research.md``). A factual question: how do
   reviewers, critics and readers use this term about books (narrators, recordings)? It
   carries no tag list, no field and no request for JSON, because a prompt that looks like a
   classification task is what stopped the search from firing in the first style trial, and
   a JSON answer came back with no grounding record at all (ADR-080; seen on calls Google was
   already answering with gemini-3.5-flash-lite, not re-tested since, ADR-089).
   The answer is a line-format note read by the scout's own helpers
   (``scouts.grounded_llm.generate_with_grounding`` and ``research.parse_research_note``):
   the evidence is the PROVIDER's record of the searches and sources, never the model's
   claim. Version 2 opens with the exact search to run. Retried up to twice when the search
   did not fire, each retry naming a different exact query (``discriminator_retry_search``);
   every miss is kept with its grounding record (absent or empty) in the evidence.
2. Decide, UNGROUNDED (``prompt_files/discriminator_decide.md``). Given the field, its
   approved tags with definitions, the exact, spelling and alias lookups in the vocabulary,
   the nearest approved tags of the same field by embedding distance, and the research note,
   the model answers one JSON object: accept, alias or reject, with a one-line reason (and a
   definition for an accept, an approved tag for an alias). An ungrounded call has no
   grounding record to lose, and it can see the whole field without stopping a search.

What the proposal is compared with: ONLY the vocabulary (the approved tags of its field,
plus the lookups). Legacy free-text styles are never shown to the model and never a
comparison target; they serve only as sample inputs for tests and the trial.

The model proposes; this module disposes. Its answer is checked, and anything that fails a
check is a ``Deferral`` (the tag stays ``proposed``, invisible, and is tried again on a later
run), never a write:

* the search must demonstrably have run (the provider's query list is not empty; a provider
  that cannot report its searches is deferred) and at least one query must contain the term,
  so a note that merely restates the proposal is not evidence;
* the note must carry its verdict line, and a verified note must have sources;
* an accept needs a verified note (the term was found in use), a field that is not closed, a
  value with no name in it (the validator's heuristic, with the names of the entities that
  suggested it) and a one-line definition;
* an alias must name an approved tag of the same field (compared form-insensitively), not
  the proposal itself.

Embedding distance is evidence only. It is computed within one field ("field: Tag —
definition" against "field: Tag"), shown with the numbers, and nothing is decided by a
threshold.

Reuse for tropes (#204, ADR-088): ``trope_vocab/discriminator.TropeDiscriminator`` subclasses
``Discriminator`` and overrides only the prompt hooks (which files, how they are rendered,
which lookups the evidence records). The research loop, the retries, the outage handling, the
evidence gate and ``check_answer`` are this module's, unchanged; the style defaults of the
hooks are the module functions below, so a style proposal sends and records exactly what it
did before (golden test in test_style_discriminator.py).
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, ValidationError, field_validator

from agentic_librarian.core.llm_json import json_payload
from agentic_librarian.scouts.grounded_llm import GroundedLLM, generate_with_grounding
from agentic_librarian.style_vocab import prompt_store, research
from agentic_librarian.style_vocab.outage import ProviderOutageError, is_provider_outage
from agentic_librarian.style_vocab.research import (
    MissedSearch,
    ResearchNote,
    describe_missed_search,
    parse_research_note,
)
from agentic_librarian.style_vocab.validation import KnownNames, canonical_form, contains_name, match_key

RESEARCH_PROMPT = "discriminator_research"
DECIDE_PROMPT = "discriminator_decide"
# Prepended on a retry: names the exact search to run, a different one on each retry.
RETRY_PROMPT = "discriminator_retry_search"
PROMPTS = (RESEARCH_PROMPT, DECIDE_PROMPT, RETRY_PROMPT)

# Research calls beyond the first while the search does not fire. The 2026-12-13 prod trial
# (research v1, one generic retry) fired on 24 of 67 calls and left 19 of 43 proposals
# undecided; the scout's research fires on about 78% of first calls. Two retries, each naming
# an exact query, as the scout allows two.
RESEARCH_RETRIES = 2
WORST_CASE_GROUNDED_CALLS = RESEARCH_RETRIES + 1
WORST_CASE_CALLS = WORST_CASE_GROUNDED_CALLS + 1

NEIGHBOURS = 5
ACCEPT, ALIAS, REJECT = "accept", "alias", "reject"
REASON_MAX = 300
DEFINITION_MAX = 160
NOTE_KEPT_CHARS = 4000
# A missed search's grounding record: no metadata, metadata without a query, no record kept.
RECORD_KINDS = ("absent", "empty", "unreported")

# Why a proposal was deferred.
SEARCH_UNREPORTED = "the provider cannot report whether a search ran"
SEARCH_MISSED_TERM = "no search query contained the term"
UNPARSEABLE = "the decision was not a valid JSON answer"
ACCEPT_UNVERIFIED = "accept without web evidence that the term is in use"
ACCEPT_CLOSED = "accept on a closed list"
ACCEPT_NAME = "accept of a value that looks like a name"
ALIAS_NOT_APPROVED = "alias target is not an approved tag of this field"
ALIAS_SELF = "alias to the proposal itself"
CALL_FAILED = "a model call failed"


@dataclass(frozen=True)
class Neighbour:
    """An approved tag of the proposal's field and its cosine distance from the proposal."""

    name: str
    distance: float


@dataclass(frozen=True)
class Proposal:
    """What the discriminator is told about one proposal.

    Attributes:
        name: The proposed tag.
        scope: Vocabulary scope (``book``, ``narrator``, ``edition``); picks the prompts' wording.
        field: The field it was proposed for.
        description: What the field measures.
        approved: ``(tag, definition)`` of every approved tag of the field.
        closed: The field takes no new tags.
        neighbours: The nearest approved tags of the field by embedding, nearest first.
        other_fields: Other fields of the scope that have an approved tag with this name.
        aliases: ``(rejected spelling, its approved alias target)`` of the field whose
            spelling is close to the proposal's.
        samples: Names of up to five entities that suggested it (titles, authors); they
            feed the name check, and the model never sees them.
        vocabulary_id: The vocabulary row; None in the trial.
    """

    name: str
    scope: str
    field: str
    description: str
    approved: tuple[tuple[str, str], ...]
    closed: bool = False
    neighbours: tuple[Neighbour, ...] = ()
    other_fields: tuple[str, ...] = ()
    aliases: tuple[tuple[str, str], ...] = ()
    samples: tuple[str, ...] = ()
    vocabulary_id: UUID | None = None

    def spelling_matches(self) -> list[str]:
        """Approved tags of the field that differ from the proposal only by spaces, hyphens,
        case or a trailing plural "s"."""
        key = loose_key(self.name)
        return [name for name, _definition in self.approved if loose_key(name) == key]


@dataclass(frozen=True)
class Verdict:
    """A decision that passed every check, ready for ``service.decide``."""

    decision: str
    reason: str
    alias_to: str | None = None
    definition: str | None = None
    evidence: Mapping = field(default_factory=dict)


@dataclass(frozen=True)
class Deferral:
    """No decision: the tag stays ``proposed``. ``detail`` is the model's own reason when it
    gave one."""

    reason: str
    detail: str | None = None
    evidence: Mapping = field(default_factory=dict)


@dataclass
class Calls:
    """Model calls made for one proposal."""

    grounded: int = 0
    ungrounded: int = 0
    search_queries: int = 0

    @property
    def total(self) -> int:
        return self.grounded + self.ungrounded


@dataclass(frozen=True)
class Outcome:
    """What the discriminator concluded about one proposal, and what it spent."""

    proposal: Proposal
    result: Verdict | Deferral
    calls: Calls


def loose_key(name: str) -> str:
    """Letters only, lower case, without a trailing plural "s": "Non-Linear Timelines" and
    "Nonlinear Timeline" share one."""
    letters = re.sub(r"[^a-z]", "", name.lower())
    return letters[:-1] if letters.endswith("s") and len(letters) > 3 else letters


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z]+", text.lower()))


def cosine_distance(a: Sequence[float], b: Sequence[float]) -> float:
    """1 − cosine similarity; 1.0 when either vector is zero."""
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    norm = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return 1.0 if norm == 0 else 1.0 - dot / norm


def nearest(vector: Sequence[float], approved: Mapping[str, Sequence[float]], k: int = NEIGHBOURS) -> list[Neighbour]:
    """The ``k`` approved tags (of ONE field) nearest to ``vector``, nearest first, ties by name."""
    scored = [Neighbour(name, round(cosine_distance(vector, other), 4)) for name, other in approved.items()]
    return sorted(scored, key=lambda n: (n.distance, n.name))[:k]


# --- prompts ------------------------------------------------------------------------------------------


def build_research_prompt(term: str, scope: str) -> str:
    """The grounded, factual question about how ``term`` is used. Version 2 opens with the
    exact search to run (version 1 opened with "report how reviewers use", and a short common
    adjective was then often answered "not found" without searching)."""
    prompt = prompt_store.load(RESEARCH_PROMPT)
    return prompt.render(term=term, subject=prompt.value(f"subject.{scope}"), query=prompt.value(f"query.{scope}"))


def build_retry_instruction(term: str, scope: str, retry: int) -> str:
    """What is prepended on retry number ``retry`` (1-based): the exact search to run now."""
    prompt = prompt_store.load(RETRY_PROMPT)
    return prompt.render(search=f'"{term}" {prompt.value(f"retry.{scope}.{retry}")}')


def describe_misses(missed: Sequence[MissedSearch]) -> str:
    """ "record absent 2, empty 1" for a deferral's detail."""
    counts = {kind: sum(1 for m in missed if (m.grounding_record or "unreported") == kind) for kind in RECORD_KINDS}
    return "record " + ", ".join(f"{kind} {count}" for kind, count in counts.items() if count)


def _lookups(proposal: Proposal) -> str:
    lines = []
    for name in proposal.spelling_matches():
        lines.append(f"- An approved tag of this field differs only in spelling: {name}")
    for spelling, target in proposal.aliases:
        lines.append(f"- {spelling!r} was already ruled a variant of the approved tag {target}")
    for other in proposal.other_fields:
        lines.append(f"- An approved tag with this name exists in another field: {other}")
    return "\n".join(lines) or "- No approved tag of any field has this name or a variant spelling of it."


def build_decide_prompt(proposal: Proposal, note: ResearchNote) -> str:
    """The ungrounded decision prompt. Names no book, author or narrator."""
    prompt = prompt_store.load(DECIDE_PROMPT)
    approved = "\n".join(f"  - {name}: {definition}" for name, definition in proposal.approved) or "  (none)"
    neighbours = (
        "\n".join(f"  - {n.name}: {n.distance:.3f}" for n in proposal.neighbours) or "  (no embeddings available)"
    )
    closed = (
        " It is a closed list: it takes no new tags, so the decision is alias or reject." if proposal.closed else ""
    )
    return prompt.render(
        thing=prompt.value(f"thing.{proposal.scope}"),
        field=proposal.field,
        description=proposal.description,
        closed=closed,
        approved=approved,
        term=proposal.name,
        lookups=_lookups(proposal),
        neighbours=neighbours,
        evidence=note.evidence_text.strip(),
    )


# --- checks -------------------------------------------------------------------------------------------


class DecisionAnswer(BaseModel):
    """The decide call's JSON answer. Lenient about case and nulls written as text."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    decision: Literal["accept", "alias", "reject"]
    alias_to: str | None = None
    definition: str | None = None
    reason: str

    @field_validator("decision", mode="before")
    @classmethod
    def _decision(cls, value: object) -> object:
        return value.strip().lower() if isinstance(value, str) else value

    @field_validator("alias_to", "definition", mode="before")
    @classmethod
    def _optional(cls, value: object) -> object:
        if isinstance(value, str):
            text = " ".join(value.split())
            return None if not text or text.lower() in {"null", "none", "n/a"} else text
        return value

    @field_validator("reason", mode="before")
    @classmethod
    def _reason(cls, value: object) -> object:
        return " ".join(value.split()) if isinstance(value, str) else value


def parse_decision(text: str) -> DecisionAnswer | None:
    """The decide call's answer, or None when it is not one valid JSON object."""
    try:
        data = json.loads(json_payload(text or ""))
        return DecisionAnswer.model_validate(data) if isinstance(data, dict) else None
    except (ValueError, ValidationError):
        return None


def research_shortfall(note: ResearchNote, term: str) -> str | None:
    """Why the research note may not be used as evidence, or None when it may.

    Built on the scout's evidence gate (``ResearchNote.shortfall``), with two differences: a
    note whose searches found NO use of the term (``VERIFIED: false``) is still evidence, of
    absence, which can justify an alias or a reject (never an accept); and a search that did
    run must have been about the term.
    """
    if note.search_fired is None:
        return SEARCH_UNREPORTED
    shortfall = note.shortfall
    if shortfall == research.NOT_VERIFIED and note.search_fired:
        shortfall = None
    if shortfall is not None:
        return shortfall
    words = _words(term)
    if not any(words <= _words(query) for query in note.search_queries or ()):
        return SEARCH_MISSED_TERM
    return None


def check_answer(proposal: Proposal, note: ResearchNote, answer: DecisionAnswer) -> str | Verdict:
    """The verdict, or the reason the answer may not be applied."""
    reason = answer.reason[:REASON_MAX] if answer.reason else ""
    if not reason:
        return UNPARSEABLE
    if answer.decision == ACCEPT:
        if note.verified is not True:
            return ACCEPT_UNVERIFIED
        if proposal.closed:
            return ACCEPT_CLOSED
        vocabulary_words = frozenset(w for name, _d in proposal.approved for w in match_key(name).split())
        if contains_name(proposal.name, KnownNames(authors=proposal.samples), vocabulary_words):
            return ACCEPT_NAME
        definition = (answer.definition or "").strip()
        if (
            len(definition.split()) < 2
            or len(definition) > DEFINITION_MAX
            or match_key(definition) == match_key(proposal.name)
        ):
            return UNPARSEABLE
        return Verdict(ACCEPT, reason, definition=definition)
    if answer.decision == ALIAS:
        wanted = match_key(canonical_form(answer.alias_to or ""))
        if wanted == match_key(proposal.name):
            return ALIAS_SELF
        target = next((name for name, _d in proposal.approved if match_key(name) == wanted), None)
        if target is None:
            return ALIAS_NOT_APPROVED
        return Verdict(ALIAS, reason, alias_to=target)
    return Verdict(REJECT, reason)


# --- the agent ----------------------------------------------------------------------------------------


class Discriminator:
    """Decides proposals with a grounded research call and an ungrounded decide call.

    A subclass for another vocabulary (tropes, ADR-088) overrides the prompt names and the
    hooks ``research_prompt``, ``retry_instruction``, ``decide_prompt`` and
    ``lookup_evidence``; everything that turns a model's answer into a verdict or a deferral
    stays here.
    """

    research_prompt_name = RESEARCH_PROMPT
    retry_prompt_name = RETRY_PROMPT
    decide_prompt_name = DECIDE_PROMPT

    def __init__(
        self,
        research_llm: GroundedLLM,
        decide_llm: GroundedLLM | None = None,
        *,
        research_model: str = "",
        decide_model: str = "",
    ):
        """Build it.

        Args:
            research_llm: The grounded provider (must report its searches: Gemini).
            decide_llm: The ungrounded provider; defaults to ``research_llm``.
            research_model: Recorded in the evidence.
            decide_model: Recorded in the evidence.
        """
        self._research_llm = research_llm
        self._decide_llm = decide_llm or research_llm
        self.research_model = research_model
        self.decide_model = decide_model

    @classmethod
    def from_settings(cls) -> Discriminator:
        """Gemini on the style scout's models: research on ``STYLE_RESEARCH_MODEL``, the
        decision on ``STYLE_CLASSIFY_MODEL`` (both default to the grounding model)."""
        from agentic_librarian.core.api_keys import gemini_api_key
        from agentic_librarian.scouts.grounded_llm import GeminiGroundedLLM
        from agentic_librarian.style_vocab import settings

        api_key = gemini_api_key()
        if not api_key:
            raise ValueError("the discriminator requires GEMINI_API_KEY (or GOOGLE_SEARCH_API_KEY)")
        research_model, decide_model = settings.research_model(), settings.classify_model()
        grounded = GeminiGroundedLLM(api_key, research_model)
        decide = grounded if decide_model == research_model else GeminiGroundedLLM(api_key, decide_model)
        return cls(grounded, decide, research_model=research_model, decide_model=decide_model)

    def _call(self, call, calls: Calls, grounded: bool):
        if grounded:
            calls.grounded += 1
        else:
            calls.ungrounded += 1
        try:
            return call()
        except Exception as error:
            if is_provider_outage(error):
                raise ProviderOutageError(f"discriminator call failed: {type(error).__name__}: {error}") from error
            raise

    # --- hooks (style defaults) ---

    def research_prompt(self, proposal: Proposal) -> str:
        """The grounded research prompt for ``proposal``."""
        return build_research_prompt(proposal.name, proposal.scope)

    def retry_instruction(self, proposal: Proposal, retry: int) -> str:
        """What is prepended on retry number ``retry`` (1-based)."""
        return build_retry_instruction(proposal.name, proposal.scope, retry)

    def decide_prompt(self, proposal: Proposal, note: ResearchNote) -> str:
        """The ungrounded decide prompt."""
        return build_decide_prompt(proposal, note)

    def lookup_evidence(self, proposal: Proposal) -> dict:
        """The lookups shown to the decide call, as the evidence records them."""
        return {"spelling_matches": proposal.spelling_matches(), "other_fields": list(proposal.other_fields)}

    def shortfall(self, proposal: Proposal, note: ResearchNote) -> str | None:
        """Why the research note may not be used as evidence (``research_shortfall``)."""
        return research_shortfall(note, proposal.name)

    def check(self, proposal: Proposal, note: ResearchNote, answer: DecisionAnswer) -> str | Verdict:
        """The verdict, or the reason the answer may not be applied (``check_answer``)."""
        return check_answer(proposal, note, answer)

    # --- the agent ---

    def _research(self, proposal: Proposal, calls: Calls) -> tuple[ResearchNote, list[str]]:
        prompt = self.research_prompt(proposal)
        sent = [self.research_prompt_name]
        note = ResearchNote("")
        # Every attempt whose search did not fire, with what the provider's record looked like:
        # "absent" (no grounding metadata) and "empty" (metadata, no query) both arrive as
        # search_queries == (), and only this tells them apart.
        missed: list[MissedSearch] = []
        for attempt in range(RESEARCH_RETRIES + 1):
            prefix = self.retry_instruction(proposal, attempt) if attempt else ""
            if attempt and self.retry_prompt_name not in sent:
                sent.append(self.retry_prompt_name)
            answer = self._call(lambda p=prefix + prompt: generate_with_grounding(self._research_llm, p), calls, True)
            note = parse_research_note(answer.text, answer.search_queries, answer.source_uris, attempt + 1)
            if note.search_fired is not False:
                break
            missed.append(describe_missed_search(attempt + 1, answer.text, answer.grounding_record))
        calls.search_queries += len(note.search_queries or ())
        return replace(note, missed_attempts=tuple(missed)), sent

    def _evidence(self, proposal: Proposal, note: ResearchNote | None, sent: Sequence[str]) -> dict:
        evidence: dict = {
            "research_model": self.research_model,
            "decide_model": self.decide_model,
            "neighbours": [{"name": n.name, "distance": n.distance} for n in proposal.neighbours],
            **self.lookup_evidence(proposal),
            "prompt_versions": prompt_store.versions(sent),
        }
        if note is not None:
            evidence.update(
                search_queries=list(note.search_queries) if note.search_queries is not None else None,
                source_count=note.source_count,
                verified=note.verified,
                research_attempts=note.attempts,
                missed_attempts=[m.to_dict() for m in note.missed_attempts],
                research_note=note.text[:NOTE_KEPT_CHARS],
            )
        return evidence

    def decide(self, proposal: Proposal) -> Outcome:
        """Research and decide one proposal.

        Returns:
            A ``Verdict`` that passed every check, or a ``Deferral`` with the reason.

        Raises:
            ProviderOutageError: The provider failed (quota, rate limit, rejected key, server
                error): the caller stops its run; nothing is recorded for this proposal.
        """
        calls = Calls()
        sent: list[str] = []
        note: ResearchNote | None = None
        try:
            note, sent = self._research(proposal, calls)
            shortfall = self.shortfall(proposal, note)
            if shortfall is not None:
                detail = describe_misses(note.missed_attempts) if note.missed_attempts else None
                return Outcome(proposal, Deferral(shortfall, detail, self._evidence(proposal, note, sent)), calls)
            sent.append(self.decide_prompt_name)
            text = self._call(
                lambda: self._decide_llm.generate(self.decide_prompt(proposal, note), grounded=False), calls, False
            )
        except ProviderOutageError:
            raise
        except Exception as error:  # noqa: BLE001 - one proposal's failure is a deferral, not a crash
            detail = f"{type(error).__name__}: {error}"[:REASON_MAX]
            return Outcome(proposal, Deferral(CALL_FAILED, detail, self._evidence(proposal, note, sent)), calls)
        evidence = self._evidence(proposal, note, sent)
        answer = parse_decision(text)
        if answer is None:
            return Outcome(proposal, Deferral(UNPARSEABLE, evidence=evidence), calls)
        checked = self.check(proposal, note, answer)
        if isinstance(checked, str):
            return Outcome(proposal, Deferral(checked, answer.reason[:REASON_MAX] or None, evidence), calls)
        return Outcome(
            proposal,
            Verdict(checked.decision, checked.reason, checked.alias_to, checked.definition, evidence),
            calls,
        )
