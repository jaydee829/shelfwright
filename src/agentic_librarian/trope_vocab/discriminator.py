"""The trope discriminator (GH #204, ADR-088): the style discriminator with trope prompts.

``TropeDiscriminator`` subclasses ``style_vocab.discriminator.Discriminator`` and overrides
only its prompt hooks. Everything that turns a model's answer into a verdict or a deferral is
shared and unchanged (ADR-085, with the prod lessons of 2026-12-13/14):

* research is GROUNDED and opens with the exact search to run (``search_plan``, below) and
  asks for short quotes; up to two retries each name a different query of the plan
  (``trope_discriminator_retry_search``); every miss is kept with its grounding record;
* the evidence is the provider's record of searches and sources, never the model's claim:
  no search record, or no query holding every content word of the name or of one of its
  parts (the echo guard), is a deferral;
* the decision is UNGROUNDED, one JSON object; an accept needs ``VERIFIED: true`` with
  sources, a one-line definition and a term with no author's name in it; an alias must name
  one of the approved tropes shown; anything that fails a check is a deferral (retried after
  three days by the run), never a write.

What the decide call is shown: the proposal and the scout's description of it, the lookups
(approved tropes that differ only in spelling, spellings already ruled aliases), and the
approved tropes nearest to it by embedding with their descriptions. Those are the ONLY alias
targets (``Proposal.approved``): the trope list has thousands of rows and cannot be listed.

COMPOUND NAMES (research v2, after the 2026-12-14 prod trial: the search fired on 10 of 46
calls). Scout trope names are often long compound descriptions ("Dying God / Gods Need Prayer
Badly", "The Wild Child (Toddler Archetype)"); asked to run the whole name as an exact quoted
search, the model ran none. ``search_parts`` splits a name on "/" when every side keeps at
least two content words (a "/" that leaves one word, as in "Teacher/Student Romance" or
"Him/Her", pairs words, and the name is searched whole), drops parentheticals, quotes and a
leading "The"; ``search_plan`` quotes the first two parts (shortest first) on the first call
and the retries, with one fallback of the first part's content words unquoted. The echo guard
accepts a query that holds every content word of any part, so a lone generic word never
passes it. The decide call sees the full name, the
parts it was searched by, and approved tropes that differ only in spelling from a part (which
are alias targets too).
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from uuid import UUID

from agentic_librarian.style_vocab import prompt_store
from agentic_librarian.style_vocab.discriminator import (
    ALIAS,
    REASON_MAX,
    SEARCH_MISSED_TERM,
    WORST_CASE_GROUNDED_CALLS,
    DecisionAnswer,
    Discriminator,
    Neighbour,
    Proposal,
    Verdict,
    check_answer,
    loose_key,
    research_shortfall,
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


_PARENTHETICAL = re.compile(r"\([^)]*\)|\[[^\]]*\]")
_SLASH = re.compile(r"\s*/\s*")
_LEADING_THE = re.compile(r"^the\s+", re.IGNORECASE)
# A connector left on either side of a part by "and/or".
_EDGE_CONNECTOR = re.compile(r"^(?:and|or)\s+|\s+(?:and|or)$", re.IGNORECASE)
# Double quotes inside a part would end the exact quoted search early.
_DOUBLE_QUOTES = re.compile('["\u201c\u201d]')
_EDGE = " ,;:-\u2013\u2014"
_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9'-]*")
STOPWORDS = frozenset(
    ["a", "an", "and", "as", "at", "by", "for", "from", "in", "into", "of", "on", "or", "the", "to", "with"]
)
# A part must keep this many content words to be searched on its own.
PART_MIN_WORDS = 2


def _clean_part(text: str) -> str:
    part = " ".join(_DOUBLE_QUOTES.sub(" ", text).split()).strip(_EDGE)
    part = _EDGE_CONNECTOR.sub("", part).strip(_EDGE)
    return _LEADING_THE.sub("", part).strip(_EDGE)


def search_parts(name: str) -> tuple[str, ...]:
    """The search terms in a trope name: split on "/", parentheticals and a leading "The"
    dropped, duplicates (any case) dropped; multi-word parts first, then shortest first. A
    name that leaves nothing is its own single part."""
    unbracketed = _PARENTHETICAL.sub(" ", name)
    parts: list[str] = []
    for raw in _SLASH.split(unbracketed):
        part = _clean_part(raw)
        if part and part.lower() not in {p.lower() for p in parts}:
            parts.append(part)
    if len(parts) > 1 and any(len(content_words(p)) < PART_MIN_WORDS for p in parts):
        parts = [_clean_part(unbracketed)]
    if not parts or not parts[0]:
        return (" ".join(name.split()),)
    return tuple(sorted(parts, key=lambda p: (len(p.split()), len(p))))


def content_words(text: str) -> frozenset[str]:
    """Lower-case words of ``text`` without punctuation or filler words."""
    return frozenset(re.findall(r"[a-z0-9]+", text.lower())) - STOPWORDS


def key_words(name: str) -> str:
    """The first part's words, filler words dropped, for an unquoted search. Never cut: the
    echo guard needs every content word of a part (a five-word cap once made this retry fail
    the guard for every longer name)."""
    words: list[str] = []
    for token in _TOKEN.findall(search_parts(name)[0]):
        if token.lower() not in STOPWORDS and token.lower() not in {w.lower() for w in words}:
            words.append(token)
    return " ".join(words)


def search_plan(name: str) -> tuple[str, ...]:
    """The exact search for each research call: the first two parts quoted, then the key words
    unquoted, then the first part quoted with "book review" when there are calls to spare."""
    parts = search_parts(name)
    words = key_words(name)
    plan: list[str] = []
    for query in (
        *(f'"{part}" trope' for part in parts[:2]),
        f"{words} trope" if words else "",
        f'"{parts[0]}" book review',
        f'"{parts[0]}" trope in books',
    ):
        if query and query not in plan:
            plan.append(query)
    return tuple(plan[:WORST_CASE_GROUNDED_CALLS])


def build_research_prompt(name: str) -> str:
    """The grounded question about how ``name``'s parts are used, opening with the exact search."""
    return prompt_store.load(RESEARCH_PROMPT).render(
        query=search_plan(name)[0],
        name=name,
        terms=" or ".join(f'"{part}"' for part in search_parts(name)),
    )


def build_retry_instruction(search: str) -> str:
    """What is prepended on a retry: the exact search to run now."""
    return prompt_store.load(RETRY_PROMPT).render(search=search)


def _short(text: str | None) -> str:
    line = " ".join((text or "").split())
    if len(line) > DESCRIPTION_SHOWN:
        line = line[: DESCRIPTION_SHOWN - 3].rstrip() + "..."
    return line or NO_DESCRIPTION


def part_spelling_matches(proposal: Proposal) -> list[tuple[str, str]]:
    """(part, approved trope) for each shown trope that differs only in spelling from a part of
    the name that is not the whole name."""
    whole = loose_key(proposal.name)
    out = []
    for part in search_parts(proposal.name):
        key = loose_key(part)
        if not key or key == whole:  # no letters: an empty key would match every such trope
            continue
        out += [(part, name) for name, _d in proposal.approved if name != proposal.name and loose_key(name) == key]
    return out


def _lookups(proposal: Proposal) -> str:
    parts = search_parts(proposal.name)
    searched = (
        # Only the parts the plan searches (the first two), not every part.
        ["- It was searched by its parts: " + ", ".join(f'"{part}"' for part in parts[:2])]
        if parts != (proposal.name,)
        else []
    )
    lines = [f"- An approved trope differs only in spelling: {name}" for name in proposal.spelling_matches()]
    lines += [
        f'- An approved trope differs only in spelling from its part "{part}": {name}'
        for part, name in part_spelling_matches(proposal)
    ]
    lines += [
        f"- {spelling!r} was already ruled a variant of the approved trope {target}"
        for spelling, target in proposal.aliases
    ]
    return "\n".join(searched + (lines or ["- No approved trope has this name or a variant spelling of it."]))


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
    # An alias target can match on any part of a compound name, by spelling or by an alias
    # already on record for that spelling.
    keys = ({key} | {loose_key(part) for part in search_parts(name)}) - {""}
    descriptions = descriptions or {}
    candidates: dict[str, str | None] = {n: d for n, d, _distance in nearest}
    for other in approved_names:
        if loose_key(other) in keys and other != name:
            candidates.setdefault(other, descriptions.get(other))
    shown_aliases = tuple((s, t) for s, t in aliases if loose_key(s) in keys and name not in (s, t))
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
        plan = search_plan(proposal.name)
        return build_retry_instruction(plan[min(retry, len(plan) - 1)])

    def shortfall(self, proposal: Proposal, note: ResearchNote) -> str | None:
        """``research_shortfall``, with the echo guard met by a query that holds every content
        word of any part of the name (case and punctuation aside), not the whole compound."""
        reason = research_shortfall(note, proposal.name)
        if reason != SEARCH_MISSED_TERM:
            return reason
        queries = [content_words(query) for query in note.search_queries or ()]
        for part in search_parts(proposal.name):
            words = content_words(part)
            if words and any(words <= query for query in queries):
                return None
        return reason

    def decide_prompt(self, proposal: Proposal, note: ResearchNote) -> str:
        return build_decide_prompt(proposal, note)

    def lookup_evidence(self, proposal: Proposal) -> dict:
        return {
            "spelling_matches": proposal.spelling_matches(),
            "aliases": [list(a) for a in proposal.aliases],
            "search_parts": list(search_parts(proposal.name)),
            "part_spelling_matches": [list(m) for m in part_spelling_matches(proposal)],
        }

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
