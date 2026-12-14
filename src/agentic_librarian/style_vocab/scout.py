"""The evidence-based style scout: research, classify, and memory for the gaps.

Driven by ``style_vocab/pipeline.py``, which sequences the steps for deep enrichment and
for the re-scout tool. It replaced the free-text ``StyleScout``, retired with the legacy
style tables (ADR-087); ``STYLE_SCOUT_MODE`` (``tags`` or ``off``) switches it.

Two models, set separately (``style_vocab/settings.py``): the research call is the only
grounded one and carries the search cost; classification, the probe and memory are
ungrounded and can run on a cheaper model.

Calls, in the order a caller makes them:

1. ``research_*``: a grounded factual question. Retried, with a firmer instruction, while
   the provider reports that the search tool did not fire, and once, asking for review
   searches, when a verified note answered every style point "not found". A narrator's or an
   edition's retry names the exact search to run instead (GH #214). ``before_retry``
   (the caller's deadline check) runs before each retry, so no new paid call starts after
   the deadline.
2. ``classify_style_evidence``: ungrounded; maps ONLY the research note onto the vocabulary.
3. ``probe_style_memory``: ungrounded; asks for checkable identity facts, with "I do not
   know this" a valid answer. ``memory.memory_gate`` compares them with the research.
4. ``classify_style_from_memory``: ungrounded; only after the gate passed, and in
   production only for the fields the evidence left empty.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace

from agentic_librarian.core.api_keys import gemini_api_key
from agentic_librarian.scouts.grounded_llm import GeminiGroundedLLM, GroundedLLM, generate_with_grounding
from agentic_librarian.scouts.metadata_scout import LLMScout
from agentic_librarian.style_vocab import memory, prompts, research
from agentic_librarian.style_vocab.memory import MemoryProbe, parse_memory_probe
from agentic_librarian.style_vocab.outage import is_provider_outage
from agentic_librarian.style_vocab.research import (
    MissedSearch,
    ResearchNote,
    describe_missed_search,
    parse_research_note,
)
from agentic_librarian.style_vocab.vocabulary import SEED_VOCABULARY, Entity, Vocabulary

logger = logging.getLogger(__name__)

# Prefix of the one log line per research attempt whose search did not fire; the rest of
# the line is a JSON object (subject, entity and ``MissedSearch.to_dict()``), never the answer.
MISSED_SEARCH_LOG = "style research missed search "

# Extra research attempts (so up to 3 calls in all): while the search tool did not fire, and
# once when a verified note found nothing about the writing.
RESEARCH_RETRIES = 2

_INSTRUCTIONS = {
    research.RETRY_SEARCH_PROMPT: research.FIRMER_INSTRUCTION,
    research.RETRY_REVIEWS_PROMPT: research.REVIEWS_INSTRUCTION,
}


def _names(names: Sequence[str]) -> str:
    return ", ".join(names) if names else "unknown"


def _retry_instruction(
    entity: Entity, retry_values: Mapping[str, str] | None, *, missed: bool, reviews: bool, call: int
) -> tuple[tuple[str, str], ...]:
    """(prompt file name, text) of each instruction prepended to a retry.

    Books and authors get the generic retries; narrators and editions (``retry_values``
    given) get one instruction that names an exact search (``research.build_narration_retry``).
    """
    if retry_values is None:
        names = ((research.RETRY_SEARCH_PROMPT,) if missed else ()) + (
            (research.RETRY_REVIEWS_PROMPT,) if reviews else ()
        )
        return tuple((name, _INSTRUCTIONS[name]) for name in names)
    text = research.build_narration_retry(entity, retry_values, missed=missed, reviews=reviews, call=call)
    return ((research.NARRATION_RETRY_PROMPT, text),)


class EvidenceStyleScout(LLMScout):
    """Scouts style tags from web evidence first and gated memory second."""

    def __init__(
        self,
        api_key: str | None = None,
        model_name: str | None = None,
        llm: GroundedLLM | None = None,
        classify_llm: GroundedLLM | None = None,
    ):
        """Build the scout.

        Args:
            api_key: Gemini API key; defaults to core.api_keys.gemini_api_key().
            model_name: Model of the research call.
            llm: The research (grounded) provider; injectable for tests.
            classify_llm: Provider of the ungrounded calls; defaults to ``llm``.
        """
        super().__init__(api_key, model_name, llm)
        self._classify_llm = classify_llm or self._llm

    @classmethod
    def from_settings(cls) -> EvidenceStyleScout:
        """The production scout: Gemini for both steps, on the configured models.

        Gemini whatever AGENT_BACKEND says: the evidence gate needs the provider's own
        record of the searches it ran, and the Claude provider has none.
        """
        from agentic_librarian.style_vocab import settings

        api_key = gemini_api_key()
        if not api_key:
            raise ValueError("EvidenceStyleScout requires a Gemini API key (GEMINI_API_KEY).")
        research_model, classify_model = settings.research_model(), settings.classify_model()
        research = GeminiGroundedLLM(api_key, research_model)
        classify = research if classify_model == research_model else GeminiGroundedLLM(api_key, classify_model)
        return cls(api_key, research_model, llm=research, classify_llm=classify)

    def search(self, title: str, author: str, **kwargs) -> dict:
        """Not a ScoutManager scout: the steps are driven separately so each can be gated."""
        raise NotImplementedError("EvidenceStyleScout is driven step by step; see the module docstring.")

    def _research(
        self,
        prompt: str,
        before_retry: Callable[[], None] | None,
        entity: Entity,
        subject: str,
        retry_values: Mapping[str, str] | None = None,
    ) -> ResearchNote:
        attempts = 0
        # Every attempt whose search did not fire (the edition-retry experiment, ADR-080).
        missed: list[MissedSearch] = []
        note = ResearchNote("")
        # A verified note that answered every style point "not found": kept, because its
        # identity facts still serve the memory gate, and replaced only by a retry that
        # found something.
        no_findings: ResearchNote | None = None
        # Retry instructions as (prompt file name, text); `sent` names every one that went
        # out, for the scout record's prompt versions.
        instruction: tuple[tuple[str, str], ...] = ()
        sent: list[str] = []
        for attempt in range(RESEARCH_RETRIES + 1):
            last_call = attempt == RESEARCH_RETRIES
            # Once a verified note is held, a retry stopped by the deadline, or failing for a
            # reason that is not a provider outage, returns that note rather than losing a
            # paid answer; the pipeline's next guarded call re-checks the deadline. A provider
            # outage is still raised: research and classification can run on different
            # models, so the next call cannot be trusted to rediscover it, and a batch must
            # stop instead of storing fallbacks and spending on.
            if attempt and before_retry is not None:
                try:
                    before_retry()
                except Exception as error:
                    if no_findings is not None:
                        return replace(
                            no_findings, attempts=attempts, retry_prompts=tuple(sent), missed_attempts=tuple(missed)
                        )
                    error.research_attempts = attempts
                    raise
            attempts = attempt + 1
            sent.extend(name for name, _text in instruction if name not in sent)
            try:
                answer = generate_with_grounding(self._llm, "".join(text for _name, text in instruction) + prompt)
            except Exception as error:
                if no_findings is not None and not is_provider_outage(error):
                    # The failed call is counted, and its prompt named: it may still be billed.
                    return replace(
                        no_findings, attempts=attempts, retry_prompts=tuple(sent), missed_attempts=tuple(missed)
                    )
                # The calls made so far are spent whatever happens next; callers that
                # enforce a budget read this (style_vocab/pipeline.py).
                error.research_attempts = attempts
                raise
            note = parse_research_note(answer.text, answer.search_queries, answer.source_uris, attempts)
            # Only a demonstrable "did not fire" is retried. Unknown (a provider with no
            # grounding record) is not: retrying could not tell us anything new.
            if note.search_fired is False:
                missed.append(describe_missed_search(attempts, answer.text, answer.grounding_record))
                logger.warning(
                    MISSED_SEARCH_LOG + json.dumps({"subject": subject, "entity": entity.value, **missed[-1].to_dict()})
                )
                # No instruction for a call that will not be made: the narration retry has
                # a search written only for the calls that exist.
                if not last_call:
                    instruction = _retry_instruction(
                        entity, retry_values, missed=True, reviews=no_findings is not None, call=attempts + 1
                    )
                continue
            if no_findings is None and note.enough_evidence and note.style_findings == 0:
                no_findings = note
                if not last_call:
                    instruction = _retry_instruction(
                        entity, retry_values, missed=False, reviews=True, call=attempts + 1
                    )
                continue
            break
        # A prose retry (style_findings None) may hold findings it does not list point by point.
        if no_findings is not None and not (note.enough_evidence and note.style_findings != 0):
            note = replace(no_findings, attempts=attempts)
        return replace(note, retry_prompts=tuple(sent), missed_attempts=tuple(missed))

    def research_work_style(
        self,
        title: str,
        authors: list[str],
        series: str | None = None,
        *,
        before_retry: Callable[[], None] | None = None,
    ) -> ResearchNote:
        """Web-researched evidence note on how one book is written."""
        subject = f'work "{title}" by {_names(authors)}'
        return self._research(
            research.build_work_research_prompt(title, authors, series), before_retry, Entity.WORK, subject
        )

    def research_author_style(self, name: str, *, before_retry: Callable[[], None] | None = None) -> ResearchNote:
        """Web-researched evidence note on how an author writes."""
        return self._research(
            research.build_author_research_prompt(name), before_retry, Entity.AUTHOR, f"author {name}"
        )

    def research_narrator_style(self, name: str, *, before_retry: Callable[[], None] | None = None) -> ResearchNote:
        """Web-researched evidence note on a narrator's performances across titles."""
        return self._research(
            research.build_narrator_research_prompt(name),
            before_retry,
            Entity.NARRATOR,
            f"narrator {name}",
            research.narrator_retry_values(name),
        )

    def research_edition_style(
        self, title: str, authors: list[str], narrators: list[str], *, before_retry: Callable[[], None] | None = None
    ) -> ResearchNote:
        """Web-researched evidence note on one audiobook recording."""
        subject = f'edition "{title}" by {_names(authors)}, narrated by {_names(narrators)}'
        return self._research(
            research.build_edition_research_prompt(title, authors, narrators),
            before_retry,
            Entity.EDITION,
            subject,
            research.edition_retry_values(title, authors, narrators),
        )

    def classify_style_evidence(
        self, entity: Entity, note: ResearchNote, vocabulary: Vocabulary = SEED_VOCABULARY
    ) -> dict | None:
        """Maps an evidence note onto the vocabulary, without web search.

        Returns the model's parsed JSON untouched (no flattening, no hoisting) for
        style_vocab.validation, or None when the note may not be classified (search did not
        fire, unverified, or no sources) or the answer is not a JSON object.

        The classifier reads ``note.evidence_text``: a line-format note exactly as stored, a
        JSON answer rendered in that same line format, so one classify prompt version serves
        either answer format (ADR-080).

        ``vocabulary`` is what the prompt offers: production passes the database's
        (``service.load_vocabulary``), so accepted tags are offered and removed ones are not.
        """
        if not note.enough_evidence:
            return None
        text = self._classify_llm.generate(
            prompts.build_classify_prompt(entity, note.evidence_text, vocabulary), grounded=False
        )
        return self._safe_extract_json(text, "Style Classify", entity.value)

    def probe_style_memory(
        self,
        entity: Entity,
        title: str | None = None,
        authors: Sequence[str] = (),
        name: str | None = None,
    ) -> MemoryProbe:
        """Asks, without search, what the model knows of the subject's identity.

        The series and the narrators are never passed in: they are what the gate checks.
        """
        if entity is Entity.WORK:
            prompt = memory.build_work_probe_prompt(title or "", authors)
        elif entity is Entity.EDITION:
            prompt = memory.build_edition_probe_prompt(title or "", authors)
        elif entity is Entity.AUTHOR:
            prompt = memory.build_author_probe_prompt(name or "")
        else:
            prompt = memory.build_narrator_probe_prompt(name or "")
        return parse_memory_probe(self._classify_llm.generate(prompt, grounded=False))

    def classify_style_from_memory(
        self,
        entity: Entity,
        subject: str,
        only: Sequence[str] | None = None,
        vocabulary: Vocabulary = SEED_VOCABULARY,
    ) -> dict | None:
        """Tags a subject from the model's memory, without search. Call only after
        ``memory.memory_gate`` passed. ``only`` restricts the fields asked about; production
        passes the fields the evidence left empty. Returns raw JSON, or None if unparseable
        or no field may be asked.
        """
        if not memory.memory_fields(entity, only, vocabulary):
            return None
        text = self._classify_llm.generate(
            memory.build_memory_classify_prompt(entity, subject, only, vocabulary), grounded=False
        )
        return self._safe_extract_json(text, "Style Memory", entity.value)
