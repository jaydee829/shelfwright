"""The trope discriminator (GH #204, ADR-088): what it is told, what it sends, and which
answers it lets through. No model, search or embedding call: the providers are scripted fakes
shared with the style discriminator's tests, whose checks this subclass must inherit intact.

Every check that turns a model's answer into a deferral is pinned here, because a deferral is
the only safe outcome of a bad answer: the trope stays proposed and invisible."""

from __future__ import annotations

import pytest

from agentic_librarian.scouts.grounded_llm import GroundedAnswer
from agentic_librarian.style_vocab import discriminator as disc
from agentic_librarian.style_vocab import prompt_store
from agentic_librarian.style_vocab.discriminator import Deferral, Verdict
from agentic_librarian.style_vocab.outage import ProviderOutageError
from agentic_librarian.trope_vocab import discriminator as tdisc
from agentic_librarian.trope_vocab.discriminator import TropeDiscriminator, trope_proposal
from test.style_fakes import ApiError
from test.unit.test_style_discriminator import FakeLLM, decision, no_search

NOTE = "- Quotes: x\n- Meaning: {meaning}\n- Kind: a trope\nVERIFIED: {verified}\nSOURCES: 2\n"
NEAREST = (
    ("Found Family", "Strangers become a chosen family.", 0.1612),
    ("Ragtag Crew", "A mismatched group on a mission.", 0.2234),
)


def searched(term: str, *, verified: bool = True, queries: tuple[str, ...] | None = None) -> GroundedAnswer:
    queries = queries if queries is not None else (f'"{term}" trope',)
    return GroundedAnswer(
        NOTE.format(meaning=f"how readers use {term}", verified=str(verified).lower()),
        queries,
        ("https://example.org/a", "https://example.org/b"),
        "present",
    )


def proposal(name: str = "Chosen Family", **overrides):
    values = {"description": "A group that picks each other as kin.", "nearest": NEAREST}
    values.update(overrides)
    return trope_proposal(name, **values)


def run(p, grounded, decisions=()):
    llm = FakeLLM(list(grounded), list(decisions))
    outcome = TropeDiscriminator(llm, research_model="research-model", decide_model="decide-model").decide(p)
    return outcome, llm


# --- what the model is told -----------------------------------------------------------------------------


def test_the_research_call_opens_with_the_exact_trope_search_and_asks_for_quotes():
    _outcome, llm = run(proposal(), [searched("Chosen Family")], [decision("reject")])
    research = llm.prompts[0][1]
    assert research.startswith('Run this web search first: "Chosen Family" trope\n')
    assert "Quotes:" in research and "VERIFIED:" in research
    # A factual question: no candidate tropes, no decision words, no JSON.
    for leak in ("Found Family", "Ragtag", "JSON", "accept", "alias", "{"):
        assert leak not in research


def test_each_retry_names_a_different_exact_query_containing_the_term_and_the_flow_records_trope_prompts():
    outcome, llm = run(
        proposal(),
        [no_search("Chosen Family"), no_search("Chosen Family"), searched("Chosen Family")],
        [decision("accept", definition="Unrelated people form a family of their own.")],
    )
    research = tdisc.build_research_prompt("Chosen Family")
    first, second = tdisc.build_retry_instruction("Chosen Family", 1), tdisc.build_retry_instruction("Chosen Family", 2)
    assert [kind for kind, _prompt in llm.prompts] == ["grounded", "grounded", "grounded", "ungrounded"]
    assert [prompt for _kind, prompt in llm.prompts[:3]] == [research, first + research, second + research]
    assert '"Chosen Family" trope in books' in first and '"Chosen Family" book review' in second
    assert first != second
    evidence = outcome.result.evidence
    assert evidence["prompt_versions"] == prompt_store.versions(
        [tdisc.RESEARCH_PROMPT, tdisc.RETRY_PROMPT, tdisc.DECIDE_PROMPT]
    )
    assert not set(evidence["prompt_versions"]) & set(disc.PROMPTS)
    assert [m["attempt"] for m in evidence["missed_attempts"]] == [1, 2]
    assert (outcome.calls.grounded, outcome.calls.ungrounded) == (3, 1)
    assert isinstance(outcome.result, Verdict) and outcome.result.decision == "accept"


def test_the_decide_prompt_shows_the_proposal_the_lookups_and_the_candidates_but_no_sample():
    p = proposal(
        "Found-Family",
        approved_names=("Found Family", "Ragtag Crew", "Mentor Dies"),
        aliases=(("Found Familys", "Found Family"), ("Mentor's Death", "Mentor Dies")),
        samples=("Ann Author",),
    )
    _outcome, llm = run(p, [searched("Found-Family")], [decision("reject")])
    prompt = llm.prompts[1][1]
    assert 'Proposed trope: "Found-Family"' in prompt
    assert "How the scout that proposed it described it: A group that picks each other as kin." in prompt
    assert "- An approved trope differs only in spelling: Found Family" in prompt
    assert "- 'Found Familys' was already ruled a variant of the approved trope Found Family" in prompt
    assert "Mentor's Death" not in prompt  # an alias of another spelling is not a lookup
    assert "  - Found Family (0.161): Strangers become a chosen family." in prompt
    assert "  - Ragtag Crew (0.223): A mismatched group on a mission." in prompt
    assert "how readers use Found-Family" in prompt
    assert "Ann Author" not in prompt


def test_the_decide_prompt_carries_the_dual_use_and_interchangeable_alias_rules():
    body = prompt_store.load(tdisc.DECIDE_PROMPT).body
    assert '"Related", "close", "overlapping" or "a kind of" is not enough' in body
    assert "a term that is also a genre name, or that names a feeling, may still be accepted" in body
    assert "These are the only tropes you may alias to." in body


def test_a_spelling_match_outside_the_nearest_set_becomes_a_shown_alias_target():
    p = proposal("Enemies-to-Lovers", nearest=NEAREST, approved_names=("Enemies to Lovers", "Found Family"))
    assert [name for name, _d in p.approved] == ["Found Family", "Ragtag Crew", "Enemies to Lovers"]
    assert p.spelling_matches() == ["Enemies to Lovers"]
    outcome, _llm = run(p, [searched("Enemies-to-Lovers")], [decision("alias", alias_to="enemies to lovers")])
    assert isinstance(outcome.result, Verdict)
    assert (outcome.result.decision, outcome.result.alias_to) == ("alias", "Enemies to Lovers")
    assert outcome.result.evidence["spelling_matches"] == ["Enemies to Lovers"]
    assert "other_fields" not in outcome.result.evidence


# --- answers that fail a check are deferred -------------------------------------------------------------


@pytest.mark.parametrize(
    ("grounded", "answer", "reason"),
    [
        pytest.param(
            searched("Chosen Family", verified=False),
            decision("accept", definition="A family chosen by its members."),
            disc.ACCEPT_UNVERIFIED,
            id="accept-without-verified-evidence",
        ),
        pytest.param(
            searched("Chosen Family"),
            decision("alias", alias_to="Mentor Dies"),
            disc.ALIAS_NOT_APPROVED,
            id="alias-to-a-trope-not-shown",
        ),
        pytest.param(
            searched("Chosen Family"),
            decision("alias", alias_to="Chosen Family"),
            disc.ALIAS_SELF,
            id="alias-to-itself",
        ),
        pytest.param(
            searched("Chosen Family", queries=("found family books",)),
            decision("reject"),
            disc.SEARCH_MISSED_TERM,
            id="echo-guard-no-query-names-the-term",
        ),
        pytest.param(
            searched("Chosen Family"),
            decision("accept", definition="Family."),
            disc.UNPARSEABLE,
            id="accept-with-a-one-word-definition",
        ),
        pytest.param(searched("Chosen Family"), "not json", disc.UNPARSEABLE, id="unparseable-answer"),
    ],
)
def test_an_answer_that_fails_a_check_is_deferred_not_applied(grounded, answer, reason):
    outcome, _llm = run(proposal(), [grounded], [answer])
    assert isinstance(outcome.result, Deferral)
    assert outcome.result.reason == reason


def test_a_search_that_never_fires_is_deferred_after_three_grounded_calls_and_no_decide_call():
    outcome, llm = run(proposal(), [no_search("Chosen Family")] * 3)
    assert isinstance(outcome.result, Deferral)
    assert outcome.calls.grounded == disc.WORST_CASE_GROUNDED_CALLS and outcome.calls.ungrounded == 0
    assert all(kind == "grounded" for kind, _prompt in llm.prompts)


def test_an_accept_of_a_term_holding_a_linked_authors_name_is_deferred():
    p = proposal("Sanderson Magic", samples=("Brandon Sanderson",))
    outcome, _llm = run(
        p, [searched("Sanderson Magic")], [decision("accept", definition="A magic system with strict rules.")]
    )
    assert isinstance(outcome.result, Deferral) and outcome.result.reason == disc.ACCEPT_NAME


def test_a_reject_needs_no_verified_evidence_and_an_alias_to_a_shown_trope_passes():
    outcome, _llm = run(proposal(), [searched("Chosen Family", verified=False)], [decision("reject")])
    assert isinstance(outcome.result, Verdict) and outcome.result.decision == "reject"
    outcome, _llm = run(proposal(), [searched("Chosen Family")], [decision("alias", alias_to="found family")])
    assert (outcome.result.decision, outcome.result.alias_to) == ("alias", "Found Family")


def test_a_provider_outage_stops_the_caller_and_another_failure_is_a_deferral():
    with pytest.raises(ProviderOutageError):
        run(proposal(), [ApiError(429)])
    outcome, _llm = run(proposal(), [searched("Chosen Family")], [ValueError("boom")])
    assert isinstance(outcome.result, Deferral) and outcome.result.reason == disc.CALL_FAILED
