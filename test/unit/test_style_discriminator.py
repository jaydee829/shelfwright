"""The discriminator (GH #72, ADR-085): what it is told, what it sends, and which answers it
lets through. No model, search or embedding call: the providers are scripted fakes.

The cases come from what the production scout proposed (test/data/style_discriminator_inputs.json):
near-aliases of approved tags, tags proposed under the wrong field, misspellings, and genuinely
new qualities. Every check that turns a model's answer into a deferral is pinned here, because
a deferral is the only safe outcome of a bad answer: the tag stays proposed and invisible.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from agentic_librarian.scouts.grounded_llm import GroundedAnswer
from agentic_librarian.style_vocab import discriminator as disc
from agentic_librarian.style_vocab import prompt_store, research
from agentic_librarian.style_vocab.discriminator import Deferral, Discriminator, Neighbour, Proposal, Verdict
from agentic_librarian.style_vocab.outage import ProviderOutageError
from agentic_librarian.style_vocab.vocabulary import SEED_VOCABULARY, Entity
from test.style_fakes import ApiError

REPO = Path(__file__).resolve().parents[2]
INPUTS = json.loads((REPO / "test" / "data" / "style_discriminator_inputs.json").read_text(encoding="utf-8"))
NOTE = "- Meaning: {meaning}\n- Usage: used in reviews\n- Kind: a quality of the writing\nVERIFIED: {verified}\nSOURCES: 3\n"


@dataclass
class FakeLLM:
    """Scripted provider. ``grounded`` answers the research calls in order; ``decisions``
    the decide calls. ``prompts`` records every prompt, grounded first-class."""

    grounded: list[GroundedAnswer | Exception] = field(default_factory=list)
    decisions: list[str | Exception] = field(default_factory=list)
    prompts: list[tuple[str, str]] = field(default_factory=list)

    def generate_with_grounding(self, prompt: str) -> GroundedAnswer:
        self.prompts.append(("grounded", prompt))
        answer = self.grounded.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def generate(self, prompt: str, grounded: bool = True) -> str:
        assert grounded is False, "the decide call must be ungrounded"
        self.prompts.append(("ungrounded", prompt))
        answer = self.decisions.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


class NoRecordLLM:
    """A provider with no grounding record (the Claude backend today)."""

    def __init__(self):
        self.calls = 0

    def generate(self, prompt: str, grounded: bool = True) -> str:
        self.calls += 1
        return NOTE.format(meaning="m", verified="true")


def searched(term: str, *, verified: bool = True, queries: tuple[str, ...] | None = None) -> GroundedAnswer:
    queries = queries if queries is not None else (f'"{term}" book review writing style',)
    return GroundedAnswer(
        NOTE.format(meaning=f"how reviewers use {term}", verified=str(verified).lower()),
        queries,
        ("https://example.org/a", "https://example.org/b"),
        "present",
    )


def no_search(term: str) -> GroundedAnswer:
    return GroundedAnswer(NOTE.format(meaning="from memory", verified="true"), (), (), "absent")


def decision(kind: str, *, alias_to=None, definition=None, reason="A clear reason.") -> str:
    return json.dumps({"decision": kind, "alias_to": alias_to, "definition": definition, "reason": reason})


def proposal(name: str, field_name: str, entity: Entity = Entity.WORK, **overrides) -> Proposal:
    style_field = SEED_VOCABULARY.get(entity, field_name)
    scope = {"work": "book", "narrator": "narrator", "edition": "edition"}[entity.value]
    other = tuple(
        f.name
        for f in SEED_VOCABULARY.fields_for(entity)
        if f.name != field_name and any(t.lower() == name.lower() for t in f.approved_names)
    )
    values = {
        "name": name,
        "scope": scope,
        "field": field_name,
        "description": style_field.description,
        "approved": tuple((t.name, t.definition) for t in style_field.approved_tags),
        "closed": style_field.closed,
        "neighbours": (Neighbour(style_field.approved_names[0], 0.21),),
        "other_fields": other,
    }
    values.update(overrides)
    return Proposal(**values)


def run(p: Proposal, grounded, decisions=()) -> tuple[disc.Outcome, FakeLLM]:
    llm = FakeLLM(list(grounded), list(decisions))
    outcome = Discriminator(llm, research_model="research-model", decide_model="decide-model").decide(p)
    return outcome, llm


# --- verdicts that pass ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "field_name", "answer", "expected"),
    [
        # Near-alias of an approved tag: misspelt or reworded.
        (
            "Emotional Intense",
            "tone",
            decision("alias", alias_to="emotionally intense"),
            ("alias", "Emotionally Intense"),
        ),
        ("Ornate Prose", "style", decision("alias", alias_to="Flowery Prose"), ("alias", "Flowery Prose")),
        (
            "Short Stories",
            "narrative_structure",
            decision("alias", alias_to="Story Collection"),
            ("alias", "Story Collection"),
        ),
        # Proposed under the wrong field: the approved tag lives elsewhere, so it is rejected here.
        ("Atmospheric", "style", decision("reject", reason="A tone tag, not a prose manner."), ("reject", None)),
        ("Ensemble Cast", "narrative_structure", decision("reject"), ("reject", None)),
        ("Stream of Consciousness", "perspective", decision("reject"), ("reject", None)),
        ("Serious", "tone", decision("reject", reason="The humor scale's lowest step."), ("reject", None)),
        # Genuinely new.
        (
            "Claustrophobic",
            "tone",
            decision("accept", definition="A tight, trapped, closed-in feeling."),
            ("accept", None),
        ),
        (
            "Self-Deprecating",
            "humor_style",
            decision("accept", definition="Jokes at the narrator's own expense."),
            ("accept", None),
        ),
    ],
)
def test_a_checked_answer_becomes_a_verdict_with_the_canonical_alias(name, field_name, answer, expected):
    outcome, llm = run(proposal(name, field_name), [searched(name)], [answer])

    assert isinstance(outcome.result, Verdict), outcome.result
    assert (outcome.result.decision, outcome.result.alias_to) == expected
    assert (outcome.calls.grounded, outcome.calls.ungrounded, outcome.calls.search_queries) == (1, 1, 1)
    assert [kind for kind, _prompt in llm.prompts] == ["grounded", "ungrounded"]


def test_the_evidence_records_models_neighbours_queries_sources_and_prompt_versions():
    p = proposal("Claustrophobic", "tone", neighbours=(Neighbour("Foreboding", 0.18), Neighbour("Dark", 0.24)))
    outcome, _llm = run(
        p, [searched("Claustrophobic")], [decision("accept", definition="A trapped, closed-in feeling.")]
    )
    evidence = outcome.result.evidence
    assert evidence["research_model"] == "research-model" and evidence["decide_model"] == "decide-model"
    assert evidence["neighbours"] == [{"name": "Foreboding", "distance": 0.18}, {"name": "Dark", "distance": 0.24}]
    assert evidence["search_queries"] == ['"Claustrophobic" book review writing style']
    assert (evidence["source_count"], evidence["verified"], evidence["research_attempts"]) == (2, True, 1)
    assert evidence["prompt_versions"] == prompt_store.versions([disc.RESEARCH_PROMPT, disc.DECIDE_PROMPT])
    assert evidence["missed_attempts"] == []
    assert evidence["research_note"].startswith("- Meaning:")
    assert outcome.result.definition == "A trapped, closed-in feeling."


def test_the_style_flow_sends_and_records_exactly_what_it_did_before_the_trope_hooks():
    """GH #204 golden: the trope discriminator subclasses `Discriminator`. For a style proposal
    every prompt sent (two missed searches, the firing retry, the decide call), in order and
    byte for byte, and the evidence's keys in order, are what the pre-#204 code produced."""
    p = proposal("Ornate Prose", "style", neighbours=(Neighbour("Flowery Prose", 0.0912),))
    outcome, llm = run(
        p,
        [no_search("Ornate Prose"), no_search("Ornate Prose"), searched("Ornate Prose")],
        [decision("alias", alias_to="Flowery Prose")],
    )
    research_prompt = disc.build_research_prompt("Ornate Prose", "book")
    note = research.parse_research_note(
        NOTE.format(meaning="how reviewers use Ornate Prose", verified="true"),
        ('"Ornate Prose" book review writing style',),
        ("https://example.org/a", "https://example.org/b"),
        3,
    )
    assert llm.prompts == [
        ("grounded", research_prompt),
        ("grounded", disc.build_retry_instruction("Ornate Prose", "book", 1) + research_prompt),
        ("grounded", disc.build_retry_instruction("Ornate Prose", "book", 2) + research_prompt),
        ("ungrounded", disc.build_decide_prompt(p, note)),
    ]
    evidence = outcome.result.evidence
    assert list(evidence) == [
        "research_model",
        "decide_model",
        "neighbours",
        "spelling_matches",
        "other_fields",
        "prompt_versions",
        "search_queries",
        "source_count",
        "verified",
        "research_attempts",
        "missed_attempts",
        "research_note",
    ]
    assert evidence["prompt_versions"] == prompt_store.versions(
        [disc.RESEARCH_PROMPT, disc.RETRY_PROMPT, disc.DECIDE_PROMPT]
    )
    assert list(evidence["prompt_versions"]) == [disc.RESEARCH_PROMPT, disc.RETRY_PROMPT, disc.DECIDE_PROMPT]
    assert (evidence["spelling_matches"], evidence["other_fields"]) == ([], [])
    assert [m["attempt"] for m in evidence["missed_attempts"]] == [1, 2]
    assert (outcome.result.decision, outcome.result.alias_to) == ("alias", "Flowery Prose")
    assert (outcome.calls.grounded, outcome.calls.ungrounded, outcome.calls.search_queries) == (3, 1, 1)


# --- what the model is told -----------------------------------------------------------------------------


def test_the_research_call_is_a_factual_question_with_no_tag_list_no_field_and_no_json():
    _outcome, llm = run(proposal("Cozy", "tone"), [searched("Cozy")], [decision("reject")])
    research_prompt = llm.prompts[0][1]
    assert '"Cozy"' in research_prompt and "VERIFIED:" in research_prompt
    for leak in ("Hopeful", "tone", "JSON", "{", "accept", "alias"):
        assert leak not in research_prompt


def test_the_decide_prompt_shows_the_field_its_tags_the_lookups_the_distances_and_the_note_but_no_sample():
    p = proposal(
        "Atmospheric",
        "style",
        samples=("An Invented Title", "Ann Author"),
        neighbours=(Neighbour("Detailed Imagery", 0.1234),),
    )
    _outcome, llm = run(p, [searched("Atmospheric")], [decision("reject")])
    decide_prompt = llm.prompts[1][1]
    assert "Field: style. The manner of the prose." in decide_prompt
    assert "  - Lyrical: Musical, graceful sentences." in decide_prompt
    assert "An approved tag with this name exists in another field: tone" in decide_prompt
    assert "  - Detailed Imagery: 0.123" in decide_prompt
    assert "how reviewers use Atmospheric" in decide_prompt
    # Names of the works that suggested it feed the name check only; the model never sees them.
    assert "An Invented Title" not in decide_prompt and "Ann Author" not in decide_prompt
    # Only the vocabulary is compared: no approved tag of another field is listed as a choice.
    assert "  - Atmospheric:" not in decide_prompt


def test_a_variant_spelling_is_shown_as_a_lookup():
    p = proposal("Non-Linear Timelines", "narrative_structure")
    assert p.spelling_matches() == ["Nonlinear Timeline"]
    prompt = disc.build_decide_prompt(p, research.parse_research_note(NOTE.format(meaning="m", verified="true")))
    assert "differs only in spelling: Nonlinear Timeline" in prompt


def test_a_closed_field_says_so_in_the_decide_prompt():
    p = proposal("Multi-Cast", "performance_type", Entity.EDITION)
    assert p.closed
    prompt = disc.build_decide_prompt(p, research.parse_research_note(NOTE.format(meaning="m", verified="true")))
    assert "It is a closed list: it takes no new tags, so the decision is alias or reject." in prompt
    assert "  - Multicast: Three or more narrators" in prompt


# --- answers that are deferred ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("p", "answer", "reason"),
    [
        # An alias must name an approved tag of THIS field: "Atmospheric" is a tone tag.
        (proposal("Moody", "style"), decision("alias", alias_to="Atmospheric"), disc.ALIAS_NOT_APPROVED),
        (proposal("Moody", "tone"), decision("alias", alias_to="Moody Vibes"), disc.ALIAS_NOT_APPROVED),
        (proposal("Moody", "tone"), decision("alias", alias_to=None), disc.ALIAS_NOT_APPROVED),
        (proposal("Moody", "tone"), decision("alias", alias_to="moody"), disc.ALIAS_SELF),
        # A closed list never gains a tag by decision.
        (
            proposal("Radio Play", "performance_type", Entity.EDITION),
            decision("accept", definition="Performed as a radio drama."),
            disc.ACCEPT_CLOSED,
        ),
        # A name (a word of a work that suggested it) is never accepted.
        (
            proposal("Kingsbridge", "tone", samples=("The Kingsbridge Chronicles",)),
            decision("accept", definition="A feeling of medieval stonework."),
            disc.ACCEPT_NAME,
        ),
        (proposal("Cozy", "tone"), decision("accept", definition=None), disc.UNPARSEABLE),
        (proposal("Cozy", "tone"), decision("accept", definition="Cozy"), disc.UNPARSEABLE),
        (proposal("Cozy", "tone"), decision("accept", definition="Warm. " * 40), disc.UNPARSEABLE),
        (proposal("Cozy", "tone"), "I think it should be accepted.", disc.UNPARSEABLE),
        (proposal("Cozy", "tone"), json.dumps({"decision": "promote", "reason": "x"}), disc.UNPARSEABLE),
        (proposal("Cozy", "tone"), json.dumps({"decision": "reject", "reason": ""}), disc.UNPARSEABLE),
    ],
)
def test_an_answer_that_fails_a_check_is_deferred_not_applied(p, answer, reason):
    outcome, _llm = run(p, [searched(p.name)], [answer])
    assert isinstance(outcome.result, Deferral)
    assert outcome.result.reason == reason


def test_an_accept_needs_evidence_that_the_term_is_in_use_but_a_reject_does_not():
    """VERIFIED: false (the search ran and found no use of the term) is evidence of absence:
    enough to reject or alias, never to accept."""
    accept, _ = run(
        proposal("Blorpish", "tone"),
        [searched("Blorpish", verified=False)],
        [decision("accept", definition="Odd.  Very odd.")],
    )
    reject, _ = run(proposal("Blorpish", "tone"), [searched("Blorpish", verified=False)], [decision("reject")])
    assert isinstance(accept.result, Deferral) and accept.result.reason == disc.ACCEPT_UNVERIFIED
    assert isinstance(reject.result, Verdict) and reject.result.decision == "reject"


# --- the search must demonstrably have run, about the term ------------------------------------------------


def empty_record(term: str) -> GroundedAnswer:
    """Grounding metadata came back, with no search query in it."""
    return GroundedAnswer(NOTE.format(meaning="not found", verified="false"), (), (), "empty")


def test_a_search_that_never_fires_is_retried_twice_each_retry_naming_an_exact_query():
    """2026-12-13 prod trial: 19 of 43 proposals deferred with the search never firing after
    one generic retry. Each retry now names the exact search to run, a different one each time."""
    outcome, llm = run(proposal("Cozy", "tone"), [no_search("Cozy"), empty_record("Cozy"), no_search("Cozy")])
    assert isinstance(outcome.result, Deferral) and outcome.result.reason == research.SEARCH_DID_NOT_FIRE
    assert (outcome.calls.grounded, outcome.calls.ungrounded) == (3, 0) == (disc.WORST_CASE_GROUNDED_CALLS, 0)
    first, second, third = (prompt for _kind, prompt in llm.prompts)
    assert first.startswith('Run this web search first: "Cozy" book review writing style')
    assert second.startswith("IMPORTANT: your previous answer did not run a web search")
    assert 'Run this exact web search now, before anything else: "Cozy" book review' in second
    assert 'Run this exact web search now, before anything else: "Cozy" novel prose' in third
    assert second.endswith(first) and third.endswith(first)
    assert outcome.result.evidence["prompt_versions"] == prompt_store.versions(
        [disc.RESEARCH_PROMPT, disc.RETRY_PROMPT]
    )


def test_every_missed_search_is_recorded_with_its_grounding_record():
    """The trial's evidence says, per attempt, whether the provider sent no grounding metadata
    at all ("absent") or metadata with no query ("empty"): both arrive as search_queries == ()."""
    outcome, _llm = run(proposal("Cozy", "tone"), [no_search("Cozy"), empty_record("Cozy"), no_search("Cozy")])
    missed = outcome.result.evidence["missed_attempts"]
    assert [(m["attempt"], m["grounding_record"], m["answer_format"]) for m in missed] == [
        (1, "absent", "lines"),
        (2, "empty", "lines"),
        (3, "absent", "lines"),
    ]
    assert "record absent 2, empty 1" in outcome.result.detail


def test_a_retry_whose_search_fires_goes_on_to_decide():
    outcome, _llm = run(proposal("Cozy", "tone"), [no_search("Cozy"), searched("Cozy")], [decision("reject")])
    assert isinstance(outcome.result, Verdict)
    assert outcome.calls.grounded == 2 and outcome.result.evidence["research_attempts"] == 2
    assert [m["grounding_record"] for m in outcome.result.evidence["missed_attempts"]] == ["absent"]


def test_the_research_prompt_puts_the_search_first_and_asks_for_quotes_from_the_pages():
    prompt = disc.build_research_prompt("Claustrophobic", "book")
    assert prompt.startswith('Run this web search first: "Claustrophobic" book review writing style\n')
    assert "- Quotes:" in prompt and "VERIFIED: true only if your searches returned" in prompt


def test_a_provider_that_cannot_report_its_searches_is_deferred():
    llm = NoRecordLLM()
    outcome = Discriminator(llm).decide(proposal("Cozy", "tone"))
    assert isinstance(outcome.result, Deferral) and outcome.result.reason == disc.SEARCH_UNREPORTED
    assert llm.calls == 1


@pytest.mark.parametrize(
    "queries",
    [
        ("book review writing style",),  # searched, but not for the term
        ("cozy mystery",),  # half the term
    ],
)
def test_a_note_whose_searches_never_asked_about_the_term_is_not_evidence(queries):
    """The echo guard: a model that restates the proposal as its own evidence, after a search
    about something else, does not get a decision."""
    outcome, _llm = run(proposal("Cozy Mystery Tone", "tone"), [searched("x", queries=queries)])
    assert isinstance(outcome.result, Deferral) and outcome.result.reason == disc.SEARCH_MISSED_TERM


def test_a_query_in_quotes_or_another_case_still_counts():
    outcome, _llm = run(
        proposal("Stream of Consciousness", "narrative_structure"),
        [searched("x", queries=('"STREAM-OF-CONSCIOUSNESS" novel prose',))],
        [decision("reject")],
    )
    assert isinstance(outcome.result, Verdict)


def test_a_verified_note_without_sources_is_deferred():
    answer = GroundedAnswer(NOTE.format(meaning="m", verified="true"), ('"Cozy" book review',), (), "present")
    outcome, _llm = run(proposal("Cozy", "tone"), [answer])
    assert isinstance(outcome.result, Deferral) and outcome.result.reason == research.NO_SOURCES


def test_a_note_without_its_verdict_line_is_deferred():
    answer = GroundedAnswer("- Meaning: comfort\n", ('"Cozy" book review',), ("u",), "present")
    outcome, _llm = run(proposal("Cozy", "tone"), [answer])
    assert isinstance(outcome.result, Deferral) and outcome.result.reason == research.NO_VERDICT_LINE


# --- failures --------------------------------------------------------------------------------------------


@pytest.mark.parametrize("where", ["research", "decide"])
def test_a_provider_outage_stops_the_caller(where):
    grounded = [ApiError(429)] if where == "research" else [searched("Cozy")]
    decisions = [ApiError(503)] if where == "decide" else []
    with pytest.raises(ProviderOutageError):
        run(proposal("Cozy", "tone"), grounded, decisions)


def test_another_call_failure_is_a_deferral():
    outcome, _llm = run(proposal("Cozy", "tone"), [searched("Cozy")], [ValueError("blocked response")])
    assert isinstance(outcome.result, Deferral) and outcome.result.reason == disc.CALL_FAILED
    assert "blocked response" in outcome.result.detail


# --- distance --------------------------------------------------------------------------------------------


def test_nearest_ranks_by_cosine_distance_within_the_given_tags_only():
    approved = {"Dark": [1.0, 0.0], "Hopeful": [0.0, 1.0], "Grim": [0.9, 0.1]}
    found = disc.nearest([1.0, 0.05], approved, k=2)
    assert [n.name for n in found] == ["Dark", "Grim"]
    assert found[0].distance == pytest.approx(disc.cosine_distance([1.0, 0.05], [1.0, 0.0]), abs=1e-4)
    assert disc.cosine_distance([0.0, 0.0], [1.0, 0.0]) == 1.0


@pytest.mark.parametrize(
    ("a", "b", "same"),
    [
        ("Non-Linear Timeline", "Nonlinear Timeline", True),
        ("Rotating POV", "Rotating POVs", True),
        ("Dark", "Dry", False),
    ],
)
def test_loose_key(a, b, same):
    assert (disc.loose_key(a) == disc.loose_key(b)) is same


def test_every_proposed_fixture_names_a_list_field_of_its_scope():
    """The fixtures stay realistic: each is a field a scout can propose into."""
    for item in INPUTS["proposed"]:
        entity = Entity.WORK if item["entity"] == "book" else Entity(item["entity"])
        style_field = SEED_VOCABULARY.get(entity, item["field"])
        assert style_field is not None and style_field.accepts_proposals, item


def test_the_decide_prompt_allows_dual_use_terms_and_aliases_only_interchangeable_terms():
    """Owner, 2026-12-13, after the v2 re-trial: Gothic is a tone as well as a genre; Cozy and
    Heartwarming were wrongly rejected as "a reader's mood"; Whimsical is not Playful and
    Serious is not Earnest. Praise stays a reason to reject (Engaging, Bold)."""
    prompt = disc.build_decide_prompt(
        proposal("Gothic", "tone"), research.parse_research_note(NOTE.format(meaning="m", verified="true"))
    )
    assert (
        "Terms with two uses: a term that is also a genre name, or that names a feeling, may still be accepted"
        in prompt
    )
    assert "only when the evidence shows it used solely as a genre label, a plot element, or praise" in prompt
    assert (
        "Alias only when reviewers use the two terms interchangeably: the same quality at the same strength" in prompt
    )
    assert '"Related", "close", "overlapping" or "a kind of" is not enough' in prompt
    assert "praise or criticism" in prompt  # still a reason to reject
    assert "it is a genre, a plot element, a mood the reader feels" not in prompt  # v1's blanket rule
