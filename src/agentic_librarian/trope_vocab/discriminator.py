"""The trope discriminator (GH #204, ADR-088): the style discriminator with trope prompts.

``TropeDiscriminator`` subclasses ``style_vocab.discriminator.Discriminator`` and overrides
only its prompt hooks. Everything that turns a model's answer into a verdict or a deferral is
shared and unchanged (ADR-085, with the prod lessons of 2026-12-13/14):

* research is GROUNDED and opens with the exact search to run (``"{term}" trope``) and asks
  for short quotes; up to two retries each name a different exact query
  (``trope_discriminator_retry_search``); every miss is kept with its grounding record;
* the evidence is the provider's record of searches and sources, never the model's claim:
  no search record, or no query containing the term (the echo guard), is a deferral;
* the decision is UNGROUNDED, one JSON object; an accept needs ``VERIFIED: true`` with
  sources, a one-line definition and a term with no author's name in it; an alias must name
  one of the approved tropes shown; anything that fails a check is a deferral (retried after
  three days by the run), never a write.

What the decide call is shown: the proposal and the scout's description of it, the lookups
(approved tropes that differ only in spelling, spellings already ruled aliases), and the
approved tropes nearest to it by embedding with their descriptions. Those are the ONLY alias
targets (``Proposal.approved``): the trope list has thousands of rows and cannot be listed.
"""

from __future__ import annotations

from collections.abc import Sequence
from uuid import UUID

from agentic_librarian.style_vocab import prompt_store
from agentic_librarian.style_vocab.discriminator import (
    ALIAS,
    REASON_MAX,
    DecisionAnswer,
    Discriminator,
    Neighbour,
    Proposal,
    Verdict,
    check_answer,
    loose_key,
)
from agentic_librarian.style_vocab.research import ResearchNote

RESEARCH_PROMPT = "trope_discriminator_research"
DECIDE_PROMPT = "trope_discriminator_decide"
RETRY_PROMPT = "trope_discriminator_retry_search"
PROMPTS = (RESEARCH_PROMPT, DECIDE_PROMPT, RETRY_PROMPT)

SCOPE = "trope"
# Nearest approved tropes shown (and allowed as alias targets).
NEIGHBOURS = 8
DESCRIPTION_SHOWN = 200
NO_DESCRIPTION = "(none given)"


def build_research_prompt(term: str) -> str:
    """The grounded question about how ``term`` is used, opening with the exact search."""
    return prompt_store.load(RESEARCH_PROMPT).render(term=term)


def build_retry_instruction(term: str, retry: int) -> str:
    """What is prepended on retry number ``retry`` (1-based): a different exact search."""
    prompt = prompt_store.load(RETRY_PROMPT)
    return prompt.render(search=f'"{term}" {prompt.value(f"retry.{retry}")}')


def _short(text: str | None) -> str:
    line = " ".join((text or "").split())
    if len(line) > DESCRIPTION_SHOWN:
        line = line[: DESCRIPTION_SHOWN - 3].rstrip() + "..."
    return line or NO_DESCRIPTION


def _lookups(proposal: Proposal) -> str:
    lines = [f"- An approved trope differs only in spelling: {name}" for name in proposal.spelling_matches()]
    lines += [
        f"- {spelling!r} was already ruled a variant of the approved trope {target}"
        for spelling, target in proposal.aliases
    ]
    return "\n".join(lines) or "- No approved trope has this name or a variant spelling of it."


def _candidates(proposal: Proposal) -> str:
    distances = {n.name: n.distance for n in proposal.neighbours}
    lines = []
    for name, description in proposal.approved:
        distance = f"{distances[name]:.3f}" if name in distances else "lookup"
        lines.append(f"  - {name} ({distance}): {_short(description)}")
    return "\n".join(lines) or "  (no approved trope is near it)"


def build_decide_prompt(proposal: Proposal, note: ResearchNote) -> str:
    """The ungrounded decision prompt. Names no book or author."""
    return prompt_store.load(DECIDE_PROMPT).render(
        term=proposal.name,
        description=_short(proposal.description),
        lookups=_lookups(proposal),
        neighbours=_candidates(proposal),
        evidence=note.evidence_text.strip(),
    )


def trope_proposal(
    name: str,
    description: str | None,
    nearest: Sequence[tuple[str, str | None, float]],
    *,
    approved_names: Sequence[str] = (),
    descriptions: dict[str, str | None] | None = None,
    aliases: Sequence[tuple[str, str]] = (),
    samples: Sequence[str] = (),
    trope_id: UUID | None = None,
) -> Proposal:
    """A ``Proposal`` for a trope.

    Args:
        name: The proposed trope.
        description: The scout's description of it, if any.
        nearest: (name, description, distance) of the nearest approved tropes, nearest first.
        approved_names: Every approved trope's name; those that differ from ``name`` only in
            spelling are shown as lookups and become alias targets too.
        descriptions: Descriptions of those spelling matches, when known.
        aliases: (rejected spelling, approved target) of every alias on record; those whose
            spelling is close to ``name`` are shown, and their targets become alias targets.
        samples: Author names of works that link it (the name check; never shown).
        trope_id: The trope row; None in a trial of a name.
    """
    key = loose_key(name)
    descriptions = descriptions or {}
    candidates: dict[str, str | None] = {n: d for n, d, _distance in nearest}
    for other in approved_names:
        if loose_key(other) == key and other != name:
            candidates.setdefault(other, descriptions.get(other))
    shown_aliases = tuple((s, t) for s, t in aliases if loose_key(s) == key and s != name)
    for _spelling, target in shown_aliases:
        candidates.setdefault(target, descriptions.get(target))
    return Proposal(
        name=name,
        scope=SCOPE,
        field=SCOPE,
        description=description or "",
        approved=tuple(candidates.items()),
        neighbours=tuple(Neighbour(n, d) for n, _description, d in nearest),
        aliases=shown_aliases,
        samples=tuple(samples),
        vocabulary_id=trope_id,
    )


class TropeDiscriminator(Discriminator):
    """``Discriminator`` with the trope prompts; checks, retries and evidence are shared."""

    research_prompt_name = RESEARCH_PROMPT
    retry_prompt_name = RETRY_PROMPT
    decide_prompt_name = DECIDE_PROMPT

    def research_prompt(self, proposal: Proposal) -> str:
        return build_research_prompt(proposal.name)

    def retry_instruction(self, proposal: Proposal, retry: int) -> str:
        return build_retry_instruction(proposal.name, retry)

    def decide_prompt(self, proposal: Proposal, note: ResearchNote) -> str:
        return build_decide_prompt(proposal, note)

    def lookup_evidence(self, proposal: Proposal) -> dict:
        return {"spelling_matches": proposal.spelling_matches(), "aliases": [list(a) for a in proposal.aliases]}

    def check(self, proposal: Proposal, note: ResearchNote, answer: DecisionAnswer) -> str | Verdict:
        """``check_answer``, except that an alias naming a shown trope by its exact name (any
        case) passes even when the two differ only in hyphens or spaces: trope names are
        unique as written, so "Enemies-to-Lovers" and "Enemies to Lovers" can both exist,
        where ``check_answer``'s form-insensitive key would call that an alias to itself."""
        if answer.decision == ALIAS and answer.alias_to:
            reason = answer.reason[:REASON_MAX] if answer.reason else ""
            wanted = answer.alias_to.strip().lower()
            exact = [name for name, _d in proposal.approved if name.lower() == wanted and name != proposal.name]
            if reason and len(exact) == 1:
                return Verdict(ALIAS, reason, alias_to=exact[0])
        return check_answer(proposal, note, answer)
