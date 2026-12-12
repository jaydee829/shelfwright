"""The evidence-based style scout: research, classify, and memory for the gaps.

Not called by production enrichment. ``StyleScout`` in ``scouts/metadata_scout.py`` still
serves it with the free-text prompts; this class sits beside it until the migration.

Calls, in the order a caller makes them:

1. ``research_*``: a grounded factual question. Retried, with a firmer instruction, while
   the provider reports that the search tool did not fire.
2. ``classify_style_evidence``: ungrounded; maps ONLY the research note onto the vocabulary.
3. ``probe_style_memory``: ungrounded; asks for checkable identity facts, with "I do not
   know this" a valid answer. ``memory.memory_gate`` compares them with the research.
4. ``classify_style_from_memory``: ungrounded; only after the gate passed, and in
   production only for the fields the evidence left empty.
"""

from __future__ import annotations

from collections.abc import Sequence

from agentic_librarian.scouts.grounded_llm import generate_with_grounding
from agentic_librarian.scouts.metadata_scout import LLMScout
from agentic_librarian.style_vocab import memory, prompts, research
from agentic_librarian.style_vocab.memory import MemoryProbe, parse_memory_probe
from agentic_librarian.style_vocab.research import ResearchNote, parse_research_note
from agentic_librarian.style_vocab.vocabulary import Entity

# Extra research attempts when the search tool did not fire (so up to 3 calls in all).
RESEARCH_RETRIES = 2


class EvidenceStyleScout(LLMScout):
    """Scouts style tags from web evidence first and gated memory second."""

    def search(self, title: str, author: str, **kwargs) -> dict:
        """Not a ScoutManager scout: the steps are driven separately so each can be gated."""
        raise NotImplementedError("EvidenceStyleScout is driven step by step; see the module docstring.")

    def _research(self, prompt: str) -> ResearchNote:
        attempts = 0
        note = ResearchNote("")
        for attempt in range(RESEARCH_RETRIES + 1):
            attempts = attempt + 1
            text = prompt if attempt == 0 else research.FIRMER_INSTRUCTION + prompt
            answer = generate_with_grounding(self._llm, text)
            note = parse_research_note(answer.text, answer.search_queries, answer.source_uris, attempts)
            # Only a demonstrable "did not fire" is retried. Unknown (a provider with no
            # grounding record) is not: retrying could not tell us anything new.
            if note.search_fired is not False:
                break
        return note

    def research_work_style(self, title: str, authors: list[str], series: str | None = None) -> ResearchNote:
        """Web-researched evidence note on how one book is written."""
        return self._research(research.build_work_research_prompt(title, authors, series))

    def research_author_style(self, name: str) -> ResearchNote:
        """Web-researched evidence note on how an author writes."""
        return self._research(research.build_author_research_prompt(name))

    def research_narrator_style(self, name: str) -> ResearchNote:
        """Web-researched evidence note on a narrator's performances across titles."""
        return self._research(research.build_narrator_research_prompt(name))

    def research_edition_style(self, title: str, authors: list[str], narrators: list[str]) -> ResearchNote:
        """Web-researched evidence note on one audiobook recording."""
        return self._research(research.build_edition_research_prompt(title, authors, narrators))

    def classify_style_evidence(self, entity: Entity, note: ResearchNote) -> dict | None:
        """Maps an evidence note onto the vocabulary, without web search.

        Returns the model's parsed JSON untouched (no flattening, no hoisting) for
        style_vocab.validation, or None when the note may not be classified (search did not
        fire, unverified, or no sources) or the answer is not a JSON object.
        """
        if not note.enough_evidence:
            return None
        text = self._llm.generate(prompts.build_classify_prompt(entity, note.text), grounded=False)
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
        return parse_memory_probe(self._llm.generate(prompt, grounded=False))

    def classify_style_from_memory(
        self,
        entity: Entity,
        subject: str,
        only: Sequence[str] | None = None,
    ) -> dict | None:
        """Tags a subject from the model's memory, without search. Call only after
        ``memory.memory_gate`` passed. ``only`` restricts the fields asked about; production
        passes the fields the evidence left empty. Returns raw JSON, or None if unparseable
        or no field may be asked.
        """
        if not memory.memory_fields(entity, only):
            return None
        text = self._llm.generate(memory.build_memory_classify_prompt(entity, subject, only), grounded=False)
        return self._safe_extract_json(text, "Style Memory", entity.value)
