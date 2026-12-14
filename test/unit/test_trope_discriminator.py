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
    plan = tdisc.search_plan("Chosen Family")
    first, second = tdisc.build_retry_instruction(plan[1]), tdisc.build_retry_instruction(plan[2])
    assert [kind for kind, _prompt in llm.prompts] == ["grounded", "grounded", "grounded", "ungrounded"]
    assert [prompt for _kind, prompt in llm.prompts[:3]] == [research, first + research, second + research]
    assert "Chosen Family trope" in first and '"Chosen Family" book review' in second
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


# --- compound trope names (the 2026-12-14 prod trial: the search fired on 10 of 46 calls) ---------------
#
# Scout trope names are often long compound descriptions; asked to run the exact quoted whole name
# the model did not search at all. The search terms are derived from the name instead.


@pytest.mark.parametrize(
    ("name", "parts"),
    [
        ("The Innocent Facade/Benevolent Betrayer", ("Innocent Facade", "Benevolent Betrayer")),
        ("Comedy of Errors / Chaos as Plot Engine", ("Comedy of Errors", "Chaos as Plot Engine")),
        ("Dying God / Gods Need Prayer Badly", ("Dying God", "Gods Need Prayer Badly")),
        ("The Debunker Pattern (Claim → Exposure → Resolution)", ("Debunker Pattern",)),
        ("The Wild Child (Toddler Archetype)", ("Wild Child",)),
        ("The Loyal Companion Pushed to the Margins", ("Loyal Companion Pushed to the Margins",)),
        ("The Woman Behind the Man / Hidden Genius", ("Hidden Genius", "Woman Behind the Man")),
        # A "/" that leaves a one-word side pairs two words; it is not two names (review of
        # 795fa78): the name is searched whole, so no single generic word passes a gate.
        ("Game as Metaphor for Life/Redemption", ("Game as Metaphor for Life/Redemption",)),
        ("Teacher/Student Romance", ("Teacher/Student Romance",)),
        ("Him/Her", ("Him/Her",)),
        ("Mother/Daughter Relationship", ("Mother/Daughter Relationship",)),
        ("Voice for the Voiceless/Social Activism", ("Social Activism", "Voice for the Voiceless")),
        ("Cryo-Sleep", ("Cryo-Sleep",)),
        ("What Happens in Vegas...", ("What Happens in Vegas...",)),
        ("Creepy Children's Show", ("Creepy Children's Show",)),
        ("Found Family / found family", ("Found Family",)),
        ("(Untitled)", ("(Untitled)",)),
    ],
)
def test_search_parts_split_on_slashes_drop_parentheticals_and_a_leading_the(name, parts):
    assert tdisc.search_parts(name) == parts


@pytest.mark.parametrize(
    ("name", "plan"),
    [
        (
            "Dying God / Gods Need Prayer Badly",
            ('"Dying God" trope', '"Gods Need Prayer Badly" trope', "Dying God trope"),
        ),
        (
            "The Loyal Companion Pushed to the Margins",
            (
                '"Loyal Companion Pushed to the Margins" trope',
                "Loyal Companion Pushed Margins trope",
                '"Loyal Companion Pushed to the Margins" book review',
            ),
        ),
        ("Cryo-Sleep", ('"Cryo-Sleep" trope', "Cryo-Sleep trope", '"Cryo-Sleep" book review')),
    ],
)
def test_the_search_plan_quotes_each_part_then_falls_back_to_the_key_words_unquoted(name, plan):
    assert tdisc.search_plan(name) == plan
    assert len(set(plan)) == len(plan) == disc.WORST_CASE_GROUNDED_CALLS


def test_a_compound_name_searches_its_parts_first_and_on_each_retry():
    name = "Dying God / Gods Need Prayer Badly"
    plan = tdisc.search_plan(name)
    outcome, llm = run(
        proposal(name),
        [no_search(name), no_search(name), searched(name, queries=(plan[2],))],
        [decision("accept", definition="A god weakens as worship fades.")],
    )
    research = tdisc.build_research_prompt(name)
    assert research.startswith(f"Run this web search first: {plan[0]}\n")
    assert f'"{name}"' in research  # the catalog's full name is given as context
    assert '"Dying God" or "Gods Need Prayer Badly"' in research
    sent = [prompt for _kind, prompt in llm.prompts[:3]]
    assert sent == [
        research,
        tdisc.build_retry_instruction(plan[1]) + research,
        tdisc.build_retry_instruction(plan[2]) + research,
    ]
    assert isinstance(outcome.result, Verdict) and outcome.result.decision == "accept"
    assert outcome.result.evidence["search_parts"] == ["Dying God", "Gods Need Prayer Badly"]


@pytest.mark.parametrize(
    ("queries", "passes"),
    [
        pytest.param(('"Gods Need Prayer Badly" book reviews',), True, id="one-part-quoted"),
        pytest.param(('"Voice for the Voiceless" trope books',), False, id="a-part-of-another-name"),
        pytest.param(("dying GOD trope",), True, id="case-and-quotes-insensitive"),
        pytest.param(("Dying God trope",), True, id="the-key-word-fallback"),
        pytest.param(("gods prayer",), False, id="some-words-of-a-part-are-not-enough"),
    ],
)
def test_the_echo_guard_accepts_a_query_naming_any_part(queries, passes):
    name = "Dying God / Gods Need Prayer Badly"
    outcome, _llm = run(proposal(name), [searched(name, queries=queries)], [decision("reject")])
    if passes:
        assert isinstance(outcome.result, Verdict)
    else:
        assert isinstance(outcome.result, Deferral) and outcome.result.reason == disc.SEARCH_MISSED_TERM


def test_the_decision_sees_the_full_name_its_parts_and_can_alias_on_a_part():
    name = "The Innocent Facade/Benevolent Betrayer"
    p = proposal(name, approved_names=("Benevolent-Betrayer", "Mentor Dies"))
    assert "Benevolent-Betrayer" in [n for n, _d in p.approved]
    outcome, llm = run(
        p, [searched(name, queries=('"Innocent Facade" trope',))], [decision("alias", alias_to="Benevolent-Betrayer")]
    )
    prompt = llm.prompts[-1][1]
    assert f'Proposed trope: "{name}"' in prompt
    assert '- It was searched by its parts: "Innocent Facade", "Benevolent Betrayer"' in prompt
    assert (
        '- An approved trope differs only in spelling from its part "Benevolent Betrayer": Benevolent-Betrayer'
        in prompt
    )
    assert (outcome.result.decision, outcome.result.alias_to) == ("alias", "Benevolent-Betrayer")


# --- adversarial pass over research v2 (before the #229 merge) ------------------------------------------


@pytest.mark.parametrize(
    ("name", "parts"),
    [
        # A quote inside a part would end the exact quoted search early.
        ('The "Chosen One" Burden', ("Chosen One Burden",)),
        ("“Not Like Other Girls” / Pick-Me", ("Pick-Me", "Not Like Other Girls")),
        # "and/or" must not leave a dangling connector on either side.
        ("Love Triangle and/or Rivalry", ("Love Triangle and/or Rivalry",)),
        ("Slow Burn and/or Second Chance", ("Slow Burn", "Second Chance")),
    ],
)
def test_search_parts_never_carry_quotes_or_dangling_connectors(name, parts):
    assert tdisc.search_parts(name) == parts
    assert all(query.count('"') in (0, 2) for query in tdisc.search_plan(name))


def test_a_name_with_no_key_words_never_searches_the_bare_word_trope():
    plan = tdisc.search_plan("And/Or")
    assert all(query.strip() != "trope" for query in plan)
    assert plan and len(set(plan)) == len(plan)


def test_an_alias_on_record_for_a_part_offers_its_target():
    """An alias target can match on any part: a rejected spelling of a part that was aliased
    before points at an approved trope, which is shown and accepted as the alias target."""
    name = "The Innocent Facade/Benevolent Betrayers"
    p = proposal(name, aliases=(("Benevolent Betrayer", "Wolf in Sheep's Clothing"), ("Mentor Dies", "Mentor Death")))
    assert p.aliases == (("Benevolent Betrayer", "Wolf in Sheep's Clothing"),)
    assert "Wolf in Sheep's Clothing" in [n for n, _d in p.approved]
    outcome, _llm = run(
        p,
        [searched(name, queries=('"Innocent Facade" trope',))],
        [decision("alias", alias_to="Wolf in Sheep's Clothing")],
    )
    assert (outcome.result.decision, outcome.result.alias_to) == ("alias", "Wolf in Sheep's Clothing")


# --- independent review of 795fa78 --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "query"),
    [
        pytest.param("Teacher/Student Romance", "teacher burnout novels", id="pair-fragment"),
        pytest.param("Him/Her", "her story books", id="pronoun-pair"),
        pytest.param("Mother/Daughter Relationship", "mother trope", id="one-word-of-a-pair"),
        pytest.param("Friends and/or Lovers", "enemies to lovers trope", id="and-or-fragment"),
    ],
)
def test_the_echo_guard_never_passes_on_one_generic_word_of_a_paired_name(name, query):
    outcome, _llm = run(proposal(name), [searched(name, queries=(query,))], [decision("reject")])
    assert isinstance(outcome.result, Deferral) and outcome.result.reason == disc.SEARCH_MISSED_TERM


@pytest.mark.parametrize(
    "name",
    [
        "Morally Grey Love Interest Who Is Secretly A Villain",
        "Hero Who Refuses The Call To Adventure Repeatedly",
        "Dying God / Gods Need Prayer Badly",
    ],
)
def test_every_planned_query_passes_the_echo_guard_when_the_model_runs_it(name):
    """The key-word retry must not be cut below a part's content words (it once kept five)."""
    for query in tdisc.search_plan(name):
        outcome, _llm = run(proposal(name), [searched(name, queries=(query,))], [decision("reject")])
        assert isinstance(outcome.result, Verdict), query


def test_a_part_with_no_letters_matches_no_approved_trope():
    """loose_key keeps letters only: a part of digits (or another script) has an empty key,
    which used to match every approved trope with no letters."""
    name = "1984 2084 / Big Brother"
    assert tdisc.search_parts(name) == ("1984 2084", "Big Brother")
    p = proposal(name, nearest=(), approved_names=("1984", "武侠", "Big Brothers"))
    assert [n for n, _d in p.approved] == ["Big Brothers"]
    # "Big Brothers" matches the whole name by spelling (digits aside), not just a part.
    assert p.spelling_matches() == ["Big Brothers"] and tdisc.part_spelling_matches(p) == []
    nameless = proposal("1984", nearest=(), approved_names=("2084", "武侠"))
    assert [n for n, _d in nameless.approved] == []


def test_the_proposal_is_never_its_own_candidate_and_the_lookup_lists_only_searched_parts():
    name = "Alpha Beta / Gamma Delta / Epsilon Zeta"
    p = proposal(name, aliases=(("Gamma Deltas", name),))
    assert name not in [n for n, _d in p.approved]
    _outcome, llm = run(p, [searched(name, queries=('"Alpha Beta" trope',))], [decision("reject")])
    prompt = llm.prompts[-1][1]
    assert '- It was searched by its parts: "Alpha Beta", "Gamma Delta"' in prompt
    assert 'Epsilon Zeta"' not in prompt.split("Lookups")[1].split("nearest")[0]
