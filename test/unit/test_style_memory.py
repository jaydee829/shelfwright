"""The memory gate, the majority merge, and provenance (round three of the style trial).

The gate cases mirror what round two showed with real books: the model declined two new
releases it had never seen, and placed a third book in the wrong series. Those must fail.
A well-known book whose facts agree with the research must pass.
"""

import dataclasses

import pytest

from agentic_librarian.scouts.grounded_llm import GroundedAnswer
from agentic_librarian.style_vocab import memory, merge, prompt_store, research
from agentic_librarian.style_vocab.memory import GateVerdict, memory_gate, parse_memory_probe
from agentic_librarian.style_vocab.merge import EVIDENCE, MEMORY, StoredTag
from agentic_librarian.style_vocab.research import (
    IdentityFacts,
    ResearchNote,
    parse_identity_facts,
    parse_research_note,
)
from agentic_librarian.style_vocab.scout import RESEARCH_RETRIES, EvidenceStyleScout
from agentic_librarian.style_vocab.validation import validate_scout_output
from agentic_librarian.style_vocab.vocabulary import SEED_VOCABULARY, Entity


def _research(facts: str, verified: bool = True, sources: int = 3) -> ResearchNote:
    text = f"Reviews describe the book.\n{facts}\nVERIFIED: {'true' if verified else 'false'}\nSOURCES: {sources}"
    return parse_research_note(text, ["a query"], ["https://a", "https://b"][:sources])


def _probe(lines: str):
    return parse_memory_probe(lines)


# --- identity facts ---


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "YEAR: 2020\nSERIES: The Locked Tomb\nSERIES_POSITION: 2",
            IdentityFacts(2020, "The Locked Tomb", True, 2.0),
        ),
        ("**YEAR:** 2020 (first published)\n**SERIES:** none (standalone)", IdentityFacts(2020, None, True)),
        ("YEAR: unknown\nSERIES: unknown\nSERIES_POSITION: none", IdentityFacts()),
        ("SERIES: Standalone", IdentityFacts(None, None, True)),
        ("SERIES: N/A", IdentityFacts(None, None, True)),
        ("SERIES_POSITION: 1.5", IdentityFacts(position=1.5)),
        # SERIES_POSITION must not be read as the SERIES line.
        ("SERIES_POSITION: 3", IdentityFacts(position=3.0)),
        ("year: 1999\nyear: 2001", IdentityFacts(year=2001)),
        ("No fact lines at all.", IdentityFacts()),
        (
            "KNOWN_WORKS: Gideon the Ninth (2019); Harrow the Ninth (2020); Untitled",
            IdentityFacts(titles=(("Gideon the Ninth", 2019), ("Harrow the Ninth", 2020), ("Untitled", None))),
        ),
        ("KNOWN_RECORDINGS: Book One; Book Two", IdentityFacts(titles=(("Book One", None), ("Book Two", None)))),
        ("NARRATORS: Moira Quirk; Someone Else", IdentityFacts(narrators=("Moira Quirk", "Someone Else"))),
    ],
)
def test_parse_identity_facts(text, expected):
    assert parse_identity_facts(text) == expected


@pytest.mark.parametrize(
    ("text", "known", "detail"),
    [
        (
            "KNOWN: true\nYEAR: 2020\nDETAIL: a necromancer in a haunted space station",
            True,
            "a necromancer in a haunted space station",
        ),
        ("KNOWN: false", False, None),
        ("I do not know this book.", None, None),
        ("known: YES\nDETAIL:", True, None),
    ],
)
def test_parse_memory_probe(text, known, detail):
    probe = parse_memory_probe(text)
    assert probe.known is known
    assert probe.detail == detail


# --- the gate: works ---

HARROW_RESEARCH = "YEAR: 2020\nSERIES: The Locked Tomb\nSERIES_POSITION: 2"


@pytest.mark.parametrize(
    ("research_facts", "probe_text", "passed", "reason"),
    [
        # A well-known book: facts agree.
        (
            HARROW_RESEARCH,
            "KNOWN: true\nYEAR: 2020\nSERIES: The Locked Tomb\nSERIES_POSITION: 2",
            True,
            "year and series agree",
        ),
        # Series wording differs in form only.
        (
            HARROW_RESEARCH,
            "KNOWN: true\nYEAR: 2020\nSERIES: Locked Tomb series\nSERIES_POSITION: 2",
            True,
            "year and series agree",
        ),
        # A year off by one (hardback versus paperback, or US versus UK) is tolerated.
        (HARROW_RESEARCH, "KNOWN: true\nYEAR: 2021\nSERIES: The Locked Tomb", True, "year and series agree"),
        # A known standalone.
        ("YEAR: 2023\nSERIES: none", "KNOWN: true\nYEAR: 2023\nSERIES: none", True, "year and series agree"),
        # Round two: the model declined both new releases.
        ("YEAR: 2026\nSERIES: The Last Horizon\nSERIES_POSITION: 5", "KNOWN: false", False, "model declined"),
        ("YEAR: 2026\nSERIES: none", "I do not know this book.", False, "no KNOWN line"),
        # Round two: a real book placed in the wrong series.
        (
            "YEAR: 2023\nSERIES: The Weirkey Chronicles\nSERIES_POSITION: 4",
            "KNOWN: true\nYEAR: 2023\nSERIES: Arcane Ascension\nSERIES_POSITION: 4",
            False,
            "series differs (memory Arcane Ascension, research The Weirkey Chronicles)",
        ),
        (
            HARROW_RESEARCH,
            "KNOWN: true\nYEAR: 2020\nSERIES: none",
            False,
            "series differs (memory none, research The Locked Tomb)",
        ),
        (
            "YEAR: 2020\nSERIES: none",
            "KNOWN: true\nYEAR: 2020\nSERIES: The Locked Tomb",
            False,
            "series differs (memory The Locked Tomb, research none)",
        ),
        (
            HARROW_RESEARCH,
            "KNOWN: true\nYEAR: 2017\nSERIES: The Locked Tomb",
            False,
            "year differs (memory 2017, research 2020)",
        ),
        # Lists number a long series differently (Death on the Nile: Poirot 17 or 18), so one apart passes.
        (
            HARROW_RESEARCH,
            "KNOWN: true\nYEAR: 2020\nSERIES: The Locked Tomb\nSERIES_POSITION: 3",
            True,
            "year and series agree",
        ),
        (
            HARROW_RESEARCH,
            "KNOWN: true\nYEAR: 2020\nSERIES: The Locked Tomb\nSERIES_POSITION: 4",
            False,
            "series position differs (memory 4, research 2)",
        ),
        # Fail closed when either side lacks a fact to compare.
        (HARROW_RESEARCH, "KNOWN: true\nSERIES: The Locked Tomb", False, "memory gave no year"),
        (HARROW_RESEARCH, "KNOWN: true\nYEAR: 2020", False, "memory gave no series line"),
        (
            "SERIES: The Locked Tomb",
            "KNOWN: true\nYEAR: 2020\nSERIES: The Locked Tomb",
            False,
            "research gave no year to check against",
        ),
        ("YEAR: 2020", "KNOWN: true\nYEAR: 2020\nSERIES: none", False, "research gave no series line to check against"),
    ],
)
def test_work_gate(research_facts, probe_text, passed, reason):
    verdict = memory_gate(Entity.WORK, _probe(probe_text), _research(research_facts))
    assert verdict == GateVerdict(passed, reason)


@pytest.mark.parametrize(
    ("note", "probe", "reason"),
    [
        (None, _probe("KNOWN: true\nYEAR: 2020\nSERIES: none"), "no verified research to check memory against"),
        (
            _research("YEAR: 2020\nSERIES: none", verified=False),
            _probe("KNOWN: true\nYEAR: 2020\nSERIES: none"),
            "no verified research to check memory against",
        ),
        # The search did not fire: the "research" is itself memory and cannot confirm memory.
        (
            parse_research_note("YEAR: 2020\nSERIES: none\nVERIFIED: true\nSOURCES: 4", [], []),
            _probe("KNOWN: true\nYEAR: 2020\nSERIES: none"),
            "no verified research to check memory against",
        ),
        (_research("YEAR: 2020\nSERIES: none"), None, "memory probe failed"),
    ],
)
def test_gate_needs_verified_research_and_a_probe(note, probe, reason):
    assert memory_gate(Entity.WORK, probe, note) == GateVerdict(False, reason)


# --- the gate: authors, narrators, editions ---

AUTHOR_RESEARCH = "KNOWN_WORKS: Gideon the Ninth (2019); Harrow the Ninth (2020); Nona the Ninth (2022)"


@pytest.mark.parametrize(
    ("probe_text", "passed", "reason"),
    [
        (
            "KNOWN: true\nKNOWN_WORKS: Gideon the Ninth (2019); Nona the Ninth (2022)",
            True,
            "2 titles agree with the research",
        ),
        # Case, a leading article and punctuation do not matter.
        ("KNOWN: true\nKNOWN_WORKS: gideon the ninth; The Harrow the Ninth!", True, "2 titles agree with the research"),
        (
            "KNOWN: true\nKNOWN_WORKS: Gideon the Ninth (2019); Some Other Book (2001)",
            False,
            "only 1 of memory's titles appear in the research (need 2)",
        ),
        (
            "KNOWN: true\nKNOWN_WORKS: Gideon the Ninth (2012); Nona the Ninth (2022)",
            False,
            "year differs for Gideon the Ninth (memory 2012, research 2019)",
        ),
        ("KNOWN: true", False, "only 0 of memory's titles appear in the research (need 2)"),
        ("KNOWN: false", False, "model declined"),
    ],
)
def test_author_gate_needs_two_shared_titles_with_matching_years(probe_text, passed, reason):
    assert memory_gate(Entity.AUTHOR, _probe(probe_text), _research(AUTHOR_RESEARCH)) == GateVerdict(passed, reason)


def test_a_title_named_in_the_body_of_the_research_note_counts():
    note = _research("The reviews praise Princess Floralinda and the Forty-Flight Tower.\n" + AUTHOR_RESEARCH)
    probe = _probe("KNOWN: true\nKNOWN_WORKS: Gideon the Ninth; Princess Floralinda and the Forty-Flight Tower")
    assert memory_gate(Entity.AUTHOR, probe, note).passed


def test_narrator_gate_shares_titles_and_ignores_years():
    note = _research("KNOWN_RECORDINGS: Gideon the Ninth; Harrow the Ninth; Nona the Ninth")
    assert memory_gate(
        Entity.NARRATOR, _probe("KNOWN: true\nKNOWN_RECORDINGS: Gideon the Ninth (1990); Nona the Ninth"), note
    ).passed
    assert not memory_gate(Entity.NARRATOR, _probe("KNOWN: true\nKNOWN_RECORDINGS: Gideon the Ninth"), note).passed


@pytest.mark.parametrize(
    ("probe_text", "narrators", "passed", "reason"),
    [
        ("KNOWN: true\nNARRATORS: Moira Quirk", ("Moira Quirk",), True, "memory named a narrator of this recording"),
        (
            "KNOWN: true\nNARRATORS: moira quirk; Another Voice",
            ("Moira Quirk",),
            True,
            "memory named a narrator of this recording",
        ),
        (
            "KNOWN: true\nNARRATORS: Someone Else",
            ("Moira Quirk",),
            False,
            "memory named none of the recording's narrators",
        ),
        ("KNOWN: true\nNARRATORS: Moira Quirk", (), False, "no narrator on record to check against"),
        ("KNOWN: false", ("Moira Quirk",), False, "model declined"),
    ],
)
def test_edition_gate_checks_memory_against_the_catalogs_narrators(probe_text, narrators, passed, reason):
    verdict = memory_gate(Entity.EDITION, _probe(probe_text), _research(""), narrators)
    assert verdict == GateVerdict(passed, reason)


# --- prompts ---


@pytest.mark.parametrize(
    "prompt",
    [
        memory.build_work_probe_prompt("Harrow the Ninth", ["Tamsyn Muir"]),
        memory.build_author_probe_prompt("Tamsyn Muir"),
        memory.build_narrator_probe_prompt("Moira Quirk"),
        memory.build_edition_probe_prompt("Harrow the Ninth", ["Tamsyn Muir"]),
    ],
)
def test_probe_prompts_forbid_search_and_make_declining_a_valid_answer(prompt):
    assert "Do not search, and do not guess." in prompt
    assert "that is a valid and useful answer: write KNOWN: false and stop" in prompt
    assert "KNOWN: true or false" in prompt


def test_probe_prompts_do_not_leak_the_facts_they_check():
    work = memory.build_work_probe_prompt("Harrow the Ninth", ["Tamsyn Muir"])
    edition = memory.build_edition_probe_prompt("Harrow the Ninth", ["Tamsyn Muir"])
    assert "Locked Tomb" not in work
    assert "SERIES: the series name, or none" in work
    assert "DETAIL:" in work
    assert "Moira Quirk" not in edition
    assert "NARRATORS: who narrates it" in edition


@pytest.mark.parametrize(
    ("entity", "only", "expected"),
    [
        (Entity.EDITION, None, ("performance_type",)),
        (Entity.EDITION, ["production_quality"], ()),
        (
            Entity.NARRATOR,
            None,
            ("pacing", "voice_differentiation", "gender_range", "accent_dialect", "pitch_tone", "emotional_range"),
        ),
        (Entity.WORK, ["lexicon", "dialogue_style", "not_a_field"], ("lexicon", "dialogue_style")),
    ],
)
def test_memory_is_never_asked_about_reviews_only_fields(entity, only, expected):
    assert memory.memory_fields(entity, only) == expected


def test_memory_classify_prompt_offers_only_the_requested_fields_and_no_new_tags():
    prompt = memory.build_memory_classify_prompt(Entity.WORK, '"Harrow the Ninth" by Tamsyn Muir', ["lexicon"])
    assert '"Harrow the Ninth" by Tamsyn Muir' in prompt
    assert "lexicon (choose one; listed from low to high):" in prompt
    assert "pacing (" not in prompt
    assert "Do not invent new tags." in prompt
    assert "An empty field is a correct answer; a guess is not." in prompt
    edition = memory.build_memory_classify_prompt(Entity.EDITION, "the audiobook")
    assert "performance_type (" in edition
    assert "production_quality (" not in edition


# --- scout: retry when the search does not fire, and the memory calls ---


class _SequenceLLM:
    """Research answers in order; every ungrounded call gets ``text``."""

    def __init__(self, answers, text='{"lexicon": "Plain"}'):
        self._answers = list(answers)
        self._text = text
        self.research_prompts: list[str] = []
        self.plain_calls: list[tuple[str, bool]] = []

    def generate_with_grounding(self, prompt):
        self.research_prompts.append(prompt)
        return self._answers[min(len(self.research_prompts), len(self._answers)) - 1]

    def generate(self, prompt, grounded=True):
        self.plain_calls.append((prompt, grounded))
        return self._text


_FIRED = GroundedAnswer("Note.\nVERIFIED: true\nSOURCES: 2", ("q",), ("https://a",))
_NOT_FIRED = GroundedAnswer("Confident note.\nVERIFIED: true\nSOURCES: 5", (), ())
_UNKNOWN = GroundedAnswer("Note.\nVERIFIED: true\nSOURCES: 2", None, None)


@pytest.mark.parametrize(
    ("answers", "calls", "fired", "attempts"),
    [
        ([_FIRED], 1, True, 1),
        ([_NOT_FIRED, _FIRED], 2, True, 2),
        ([_NOT_FIRED, _NOT_FIRED, _FIRED], 3, True, 3),
        # Still no search after the two retries: recorded as "did not fire".
        ([_NOT_FIRED, _NOT_FIRED, _NOT_FIRED, _FIRED], 3, False, 3),
        # A provider that cannot report its searches is not retried: nothing would be learned.
        ([_UNKNOWN, _FIRED], 1, None, 1),
    ],
)
def test_research_is_retried_with_a_firmer_instruction_while_the_search_does_not_fire(answers, calls, fired, attempts):
    llm = _SequenceLLM(answers)
    note = EvidenceStyleScout(api_key="fake-key", llm=llm).research_work_style("A Book", ["An Author"])
    assert len(llm.research_prompts) == calls
    assert note.search_fired is fired
    assert note.attempts == attempts
    assert not llm.research_prompts[0].startswith("IMPORTANT")
    assert all(
        p.startswith("IMPORTANT: your previous answer did not use web search.") for p in llm.research_prompts[1:]
    )
    assert all(p.endswith(llm.research_prompts[0]) for p in llm.research_prompts[1:])
    assert calls <= RESEARCH_RETRIES + 1


_POINTS = ("Point of view", "Tense", "Prose", "Pace")
_FACTS = "YEAR: 2012\nSERIES: none\nVERIFIED: true\nSOURCES: 2"
# The 2026-12 pilot's failure: one identity search, the subject verified, every point "not found".
_NOTHING = GroundedAnswer("\n".join(f"- {p}: not found" for p in _POINTS) + f"\n\n{_FACTS}", ("q",), ("https://a",))
_FOUND = GroundedAnswer(
    "- Point of view: first person\n- Tense: past\n- Prose: not found\n- Pace: brisk\n\n" + _FACTS,
    ("q review writing style",),
    ("https://a", "https://b"),
)
_UNVERIFIED = GroundedAnswer("- Tense: not found\nVERIFIED: false\nSOURCES: 0", ("q",), ())


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        (_NOTHING, 0),
        (_FOUND, 3),
        (GroundedAnswer("* **Tone:** Not found.\n1. Pace: unknown\n" + _FACTS, ("q",), ("u",)), 0),
        # Prose with no point lines: nothing to count, so no retry is triggered by it.
        (GroundedAnswer("A brisk, first-person thriller.\n" + _FACTS, ("q",), ("u",)), None),
    ],
)
def test_style_findings_count_points_answered_with_something_other_than_not_found(answer, expected):
    assert parse_research_note(answer.text, answer.search_queries, answer.source_uris).style_findings == expected


@pytest.mark.parametrize(
    ("answers", "calls", "findings", "attempts"),
    [
        # The retry asks for reviews and finds the writing: its note is kept.
        ([_NOTHING, _FOUND], 2, 3, 2),
        # The retry finds nothing either: the first verified note is kept, with both calls counted.
        ([_NOTHING, _NOTHING, _FOUND], 2, 0, 2),
        # A retry that comes back unverified does not replace the verified note.
        ([_NOTHING, _UNVERIFIED], 2, 0, 2),
        # A verified retry written as prose has no point lines to count; it may hold findings, so it is kept.
        ([_NOTHING, GroundedAnswer("A brisk first-person thriller.\n" + _FACTS, ("q review",), ("u",))], 2, None, 2),
        # Search did not fire, then a note with nothing: one review retry is still left in the three calls.
        ([_NOT_FIRED, _NOTHING, _FOUND], 3, 3, 3),
        # An unverified note is not re-researched: the book was not found, reviews will not help.
        ([_UNVERIFIED, _FOUND], 1, 0, 1),
        ([_FOUND], 1, 3, 1),
    ],
)
def test_a_verified_note_with_no_style_findings_is_researched_once_more_for_reviews(answers, calls, findings, attempts):
    llm = _SequenceLLM(answers)
    note = EvidenceStyleScout(api_key="fake-key", llm=llm).research_work_style("A Book", ["An Author"])
    assert len(llm.research_prompts) == calls <= RESEARCH_RETRIES + 1
    assert note.style_findings == findings
    assert note.attempts == attempts
    if note.verified:
        assert note.enough_evidence
    retries = [p for p in llm.research_prompts[1:] if research.REVIEWS_INSTRUCTION in p]
    assert len(retries) == (1 if _NOTHING in answers[: calls - 1] else 0)
    assert all(p.endswith(llm.research_prompts[0]) for p in llm.research_prompts[1:])


class _FailingRetryLLM(_SequenceLLM):
    """Answers the first research call, then raises on the next one."""

    def __init__(self, first, error):
        super().__init__([first])
        self._error = error

    def generate_with_grounding(self, prompt):
        self.research_prompts.append(prompt)
        if len(self.research_prompts) > 1:
            raise self._error
        return self._answers[0]


def test_a_failed_review_retry_keeps_the_verified_note_and_counts_the_failed_call():
    # Not an outage (a malformed request, a blocked answer): the paid, verified note stands.
    llm = _FailingRetryLLM(_NOTHING, ValueError("blocked response"))
    note = EvidenceStyleScout(api_key="fake-key", llm=llm).research_work_style("A Book", ["An Author"])
    assert len(llm.research_prompts) == 2
    assert note.enough_evidence and note.style_findings == 0
    assert note.attempts == 2
    # The failed retry was sent (and may be billed): its prompt is named for the record.
    assert note.retry_prompts == ("research_retry_reviews",)


@pytest.mark.parametrize("status", [429, 503])
def test_an_outage_on_the_review_retry_propagates_with_both_calls_counted(status):
    """Codex on #209: research and classification may run on different models, so the next
    call cannot be trusted to rediscover a research-model outage. It is raised here."""
    from test.style_fakes import ApiError

    llm = _FailingRetryLLM(_NOTHING, ApiError(status, "unavailable"))
    with pytest.raises(ApiError) as raised:
        EvidenceStyleScout(api_key="fake-key", llm=llm).research_work_style("A Book", ["An Author"])
    assert len(llm.research_prompts) == 2
    assert raised.value.research_attempts == 2


def test_a_deadline_before_the_review_retry_keeps_the_verified_note_with_no_new_call():
    from agentic_librarian.style_vocab.pipeline import TimeBudgetExceededError

    def deadline_passed():
        raise TimeBudgetExceededError("spent")

    llm = _SequenceLLM([_NOTHING, _FOUND])
    note = EvidenceStyleScout(api_key="fake-key", llm=llm).research_work_style(
        "A Book", ["An Author"], before_retry=deadline_passed
    )
    assert len(llm.research_prompts) == 1
    assert note.enough_evidence and note.style_findings == 0
    assert note.attempts == 1
    assert note.retry_prompts == ()  # the deadline stopped the retry before it was sent


def test_without_a_verified_note_a_failed_retry_still_raises_with_its_calls_counted():
    from test.style_fakes import ApiError

    llm = _FailingRetryLLM(_NOT_FIRED, ApiError(503, "overloaded"))
    with pytest.raises(ApiError) as raised:
        EvidenceStyleScout(api_key="fake-key", llm=llm).research_work_style("A Book", ["An Author"])
    assert raised.value.research_attempts == 2


@pytest.mark.parametrize(
    ("answers", "expected"),
    [
        ([_FIRED], ()),
        ([_NOT_FIRED, _FIRED], ("research_retry_search",)),
        ([_NOTHING, _FOUND], ("research_retry_reviews",)),
        # The retry found nothing and the first note is kept: the retry was still sent.
        ([_NOTHING, _NOTHING], ("research_retry_reviews",)),
        # The third call carries both instructions; each is named once, in the order first sent.
        ([_NOTHING, _NOT_FIRED, _FOUND], ("research_retry_reviews", "research_retry_search")),
        ([_NOT_FIRED, _NOTHING, _FOUND], ("research_retry_search", "research_retry_reviews")),
    ],
)
def test_the_note_names_every_retry_instruction_that_was_sent(answers, expected):
    """The scout record stores these prompts' versions (ADR-079); a retry that is not named
    would leave a prompt change to it unmeasurable."""
    llm = _SequenceLLM(answers)
    note = EvidenceStyleScout(api_key="fake-key", llm=llm).research_work_style("A Book", ["An Author"])
    assert note.retry_prompts == expected
    sent = "".join(llm.research_prompts[1:])
    assert all(prompt_store.load(name).render() in sent for name in expected)


def test_the_research_prompts_ask_for_a_separate_review_search():
    prompts = [
        research.build_work_research_prompt("A Book", ["An Author"]),
        research.build_author_research_prompt("An Author"),
        research.build_narrator_research_prompt("A Narrator"),
        research.build_edition_research_prompt("A Book", ["An Author"], ["A Narrator"]),
    ]
    assert all("Run at least two separate web searches" in p for p in prompts[:2])
    # Narrator and edition research (GH #214) names its first search exactly, then asks for more.
    for prompt in prompts[2:]:
        assert prompt.startswith("Run this web search first: ")
        assert "\n\nThen run at least one more web search for listener reviews" in prompt
    assert '"A Book An Author review writing style"' in prompts[0]


def test_probe_and_memory_classification_are_ungrounded():
    llm = _SequenceLLM([_FIRED], "KNOWN: true\nYEAR: 2020\nSERIES: none")
    scout = EvidenceStyleScout(api_key="fake-key", llm=llm)
    probe = scout.probe_style_memory(Entity.WORK, "Harrow the Ninth", ["Tamsyn Muir"])
    assert probe.known is True
    assert probe.facts.year == 2020
    llm._text = '{"lexicon": "Elevated"}'
    out = scout.classify_style_from_memory(Entity.WORK, '"Harrow the Ninth" by Tamsyn Muir', ["lexicon"])
    assert out == {"lexicon": "Elevated"}
    assert [grounded for _, grounded in llm.plain_calls] == [False, False]
    assert llm.plain_calls[0][0] == memory.build_work_probe_prompt("Harrow the Ninth", ["Tamsyn Muir"])
    assert llm.research_prompts == []


def test_memory_classification_makes_no_call_when_no_field_may_be_asked():
    llm = _SequenceLLM([_FIRED])
    scout = EvidenceStyleScout(api_key="fake-key", llm=llm)
    assert scout.classify_style_from_memory(Entity.EDITION, "the audiobook", ["production_quality"]) is None
    assert llm.plain_calls == []


def test_the_evidence_scout_is_not_a_scout_manager_scout():
    with pytest.raises(NotImplementedError, match="step by step"):
        EvidenceStyleScout(api_key="fake-key", llm=_SequenceLLM([_FIRED])).search("A Book", "An Author")


# --- merging runs: two of three, median for scales ---


def _validated(*answers, entity=Entity.WORK):
    return [validate_scout_output(raw, entity, provenance=EVIDENCE) for raw in answers]


def test_the_merge_constants_are_three_runs_and_two_to_agree():
    assert (merge.CLASSIFY_RUNS, merge.MAJORITY_THRESHOLD) == (3, 2)


@pytest.mark.parametrize(
    ("runs", "expected"),
    [
        ([["Dark", "Grim"], ["Dark"], ["Dark", "Hopeful"]], ["Dark"]),
        ([["Dark", "Grim"], ["Grim"], ["Dark", "Grim"]], ["Grim", "Dark"]),
        ([["Dark"], [], []], []),
        ([[], [], []], []),
        # Two surviving runs: both must agree.
        ([["Hopeful"], ["Hopeful", "Earnest"]], ["Hopeful"]),
        # One surviving run cannot reach two.
        ([["Dark"]], []),
        # Three tags each reach two votes but the field holds three at most: all kept, in vocabulary order.
        ([["Dark", "Grim"], ["Dark", "Gritty"], ["Grim", "Gritty"]], ["Dark", "Grim", "Gritty"]),
    ],
)
def test_list_fields_keep_tags_at_least_two_runs_gave(runs, expected):
    accepted, proposed = merge.merge_runs(_validated(*[{"tone": r} for r in runs]), Entity.WORK)
    assert accepted["tone"] == expected
    assert proposed == {}


def test_majority_is_capped_at_the_field_maximum_most_agreed_first():
    runs = [{"humor_style": ["Dry", "Witty"]}, {"humor_style": ["Witty", "Snarky"]}, {"humor_style": ["Dry", "Snarky"]}]
    accepted, _ = merge.merge_runs(_validated(*runs), Entity.WORK)
    # All three have two votes; the field holds two; vocabulary order breaks the tie.
    assert accepted["humor_style"] == ["Dry", "Witty"]


@pytest.mark.parametrize(
    ("runs", "expected"),
    [
        (["Brisk", "Fast-Paced", "Brisk"], ["Brisk"]),
        (["Slow-Burn", "Measured", "Fast-Paced"], ["Measured"]),
        # Two answers: the lower of the two.
        (["Brisk", None, "Fast-Paced"], ["Brisk"]),
        (["Brisk", None, None], []),
        ([None, None, None], []),
    ],
)
def test_scales_take_the_median_of_the_runs_that_answered(runs, expected):
    accepted, _ = merge.merge_runs(_validated(*[{"pacing": r} for r in runs]), Entity.WORK)
    assert accepted["pacing"] == expected


def test_a_new_tag_needs_two_runs_too_and_takes_only_the_room_left():
    runs = [
        {
            "tone": ["Dark", "Quietly Menacing"],
            "humor_style": [
                "Dry",
                "Witty",
            ],
        },
        {"tone": ["Dark", "Quietly Menacing"], "humor_style": ["Dry", "Witty"]},
        {"tone": ["Dark", "Tight"], "humor_style": ["Dry", "Witty"]},
    ]
    accepted, proposed = merge.merge_runs(_validated(*runs), Entity.WORK)
    assert accepted["tone"] == ["Dark"]
    assert proposed == {"tone": ["Quietly Menacing"]}
    assert accepted["humor_style"] == ["Dry", "Witty"]


def test_every_field_of_the_entity_is_in_the_merged_result():
    accepted, _ = merge.merge_runs(_validated({"pacing": "Brisk"}), Entity.WORK)
    assert set(accepted) == {f.name for f in SEED_VOCABULARY.fields_for(Entity.WORK)}


# --- combining evidence and memory, with provenance ---


def test_memory_fills_only_fields_the_evidence_left_empty_and_evidence_wins_elsewhere():
    evidence = {"pacing": ["Brisk"], "tone": ["Dark"]}
    from_memory = {"pacing": ["Fast-Paced"], "tone": ["Hopeful", "Earnest"], "lexicon": ["Plain"], "style": ["Lyrical"]}
    merged = merge.combine(evidence, {}, from_memory, Entity.WORK)
    assert merged.tags["pacing"] == [StoredTag("Brisk", EVIDENCE)]
    assert merged.tags["tone"] == [StoredTag("Dark", EVIDENCE)]
    assert merged.tags["lexicon"] == [StoredTag("Plain", MEMORY)]
    assert merged.tags["style"] == [StoredTag("Lyrical", MEMORY)]
    assert merged.tags["humor"] == []
    assert merged.person_differences == []
    assert merged.coverage() == {"fields": 14, EVIDENCE: 2, MEMORY: 2, "empty": 10}
    assert merged.field_source("pacing") == EVIDENCE
    assert merged.field_source("lexicon") == MEMORY
    assert merged.field_source("humor") is None
    assert merged.readable()["lexicon"] == ["Plain"]


def test_without_a_gate_pass_nothing_comes_from_memory():
    merged = merge.combine({"pacing": ["Brisk"]}, {}, None, Entity.WORK)
    assert merged.coverage() == {"fields": 14, EVIDENCE: 1, MEMORY: 0, "empty": 13}
    assert all(tag.provenance == EVIDENCE for tags in merged.tags.values() for tag in tags)


def test_memory_cannot_introduce_a_tag_outside_the_approved_list():
    merged = merge.combine({}, {}, {"tone": ["Devastating", "Dark"]}, Entity.WORK)
    assert merged.tags["tone"] == [StoredTag("Dark", MEMORY)]


def test_a_proposal_does_not_cover_a_field_so_memory_may_still_fill_it():
    merged = merge.combine({}, {"tone": ["Quietly Menacing"]}, {"tone": ["Dark"]}, Entity.WORK)
    assert merged.tags["tone"] == [StoredTag("Dark", MEMORY), StoredTag("Quietly Menacing", EVIDENCE, proposed=True)]
    assert merged.field_source("tone") == MEMORY
    assert merged.readable()["tone"] == ["Dark"]


@pytest.mark.parametrize(
    ("entity", "evidence", "from_memory", "field_name", "expected"),
    [
        # Reviews only: memory may never supply these, even when the evidence is silent.
        (
            Entity.EDITION,
            {},
            {"production_quality": ["Studio Polish"], "performance_type": ["Full Cast"]},
            "production_quality",
            [],
        ),
        (
            Entity.EDITION,
            {},
            {"production_quality": ["Studio Polish"], "performance_type": ["Full Cast"]},
            "performance_type",
            [StoredTag("Full Cast", MEMORY)],
        ),
        (Entity.NARRATOR, {}, {"consistency": ["Steady"], "pacing": ["Brisk"]}, "consistency", []),
        (Entity.NARRATOR, {}, {"consistency": ["Steady"], "pacing": ["Brisk"]}, "pacing", [StoredTag("Brisk", MEMORY)]),
        (
            Entity.NARRATOR,
            {"consistency": ["Uneven"]},
            {"consistency": ["Steady"]},
            "consistency",
            [StoredTag("Uneven", EVIDENCE)],
        ),
    ],
)
def test_reviews_only_fields_never_take_memory(entity, evidence, from_memory, field_name, expected):
    assert merge.combine(evidence, {}, from_memory, entity).tags[field_name] == expected


def test_a_differing_grammatical_person_is_stored_from_both_and_both_are_read():
    # Round two: the evidence for a second-person novel lost Second-Person. A book can also
    # be told in two persons, so neither side is hidden: both are stored with their provenance.
    evidence = {"perspective": ["Third-Person Limited", "Rotating POVs"]}
    from_memory = {"perspective": ["Second-Person", "Rotating POVs"]}
    merged = merge.combine(evidence, {}, from_memory, Entity.WORK)
    assert merged.tags["perspective"] == [
        StoredTag("Third-Person Limited", EVIDENCE),
        StoredTag("Rotating POVs", EVIDENCE),
        StoredTag("Second-Person", MEMORY),
    ]
    assert merged.person_differences == [
        {"field": "perspective", "evidence": ["Third-Person Limited"], "memory": ["Second-Person"]}
    ]
    assert merged.readable()["perspective"] == ["Third-Person Limited", "Rotating POVs", "Second-Person"]
    assert merged.field_source("perspective") == EVIDENCE
    assert merged.to_dict()["tags"]["perspective"][2] == {
        "name": "Second-Person",
        "provenance": "memory",
        "proposed": False,
    }
    assert merged.to_dict()["person_differences"] == merged.person_differences


def test_no_stored_tag_can_be_marked_disputed():
    assert [f.name for f in dataclasses.fields(StoredTag)] == ["name", "provenance", "proposed"]
    assert "disputes" not in merge.combine({}, {}, None, Entity.WORK).to_dict()


@pytest.mark.parametrize(
    ("evidence", "from_memory", "expected", "differs"),
    [
        # Same person: memory adds nothing to a covered part.
        (["First-Person"], ["First-Person", "Single POV"], [StoredTag("First-Person", EVIDENCE)], False),
        # Evidence names no person at all: memory supplies that one missing part.
        (
            ["Rotating POVs"],
            ["Third-Person Limited", "Dual POV"],
            [StoredTag("Rotating POVs", EVIDENCE), StoredTag("Third-Person Limited", MEMORY)],
            False,
        ),
        # A book in two persons: memory names both, evidence found one. The other is added.
        (
            ["First-Person", "Unreliable Narrator"],
            ["First-Person", "Second-Person"],
            [
                StoredTag("First-Person", EVIDENCE),
                StoredTag("Unreliable Narrator", EVIDENCE),
                StoredTag("Second-Person", MEMORY),
            ],
            True,
        ),
        # Evidence is silent on tense: memory may add it.
        (
            ["First-Person"],
            ["First-Person", "Present Tense"],
            [StoredTag("First-Person", EVIDENCE), StoredTag("Present Tense", MEMORY)],
            False,
        ),
        # Evidence says present tense and memory does not mention it: nothing changes.
        (
            ["First-Person", "Present Tense"],
            ["First-Person"],
            [StoredTag("First-Person", EVIDENCE), StoredTag("Present Tense", EVIDENCE)],
            False,
        ),
        # The widest real case fits the maximum: two persons, a viewpoint count, both modifiers.
        (
            ["First-Person", "Rotating POVs", "Unreliable Narrator"],
            ["Second-Person", "Present Tense", "Dual POV"],
            [
                StoredTag("First-Person", EVIDENCE),
                StoredTag("Rotating POVs", EVIDENCE),
                StoredTag("Unreliable Narrator", EVIDENCE),
                StoredTag("Second-Person", MEMORY),
                StoredTag("Present Tense", MEMORY),
            ],
            True,
        ),
        # Origin in the 2026-12 pilot: limited and omniscient are both third person, so memory's
        # other mode contradicts the evidence instead of adding a person. Nothing is added.
        (
            ["Third-Person Limited", "Rotating POVs"],
            ["Third-Person Omniscient"],
            [StoredTag("Third-Person Limited", EVIDENCE), StoredTag("Rotating POVs", EVIDENCE)],
            True,
        ),
        # A different grammatical person beside a third-person mode is still added.
        (
            ["Third-Person Omniscient"],
            ["Third-Person Limited", "First-Person"],
            [StoredTag("Third-Person Omniscient", EVIDENCE), StoredTag("First-Person", MEMORY)],
            True,
        ),
        # No room left: nothing is added past the field maximum.
        (
            ["Single POV", "Unreliable Narrator", "Ensemble Cast", "Dual POV", "Rotating POVs"],
            ["First-Person"],
            [
                StoredTag("Single POV", EVIDENCE),
                StoredTag("Unreliable Narrator", EVIDENCE),
                StoredTag("Ensemble Cast", EVIDENCE),
                StoredTag("Dual POV", EVIDENCE),
                StoredTag("Rotating POVs", EVIDENCE),
            ],
            False,
        ),
    ],
)
def test_perspective_parts(evidence, from_memory, expected, differs):
    merged = merge.combine({"perspective": evidence}, {}, {"perspective": from_memory}, Entity.WORK)
    assert merged.tags["perspective"] == expected
    assert bool(merged.person_differences) is differs
    assert len(merged.tags["perspective"]) <= SEED_VOCABULARY.get(Entity.WORK, "perspective").max_tags


def test_perspective_holds_two_persons_a_viewpoint_count_and_both_modifiers():
    assert SEED_VOCABULARY.get(Entity.WORK, "perspective").max_tags == 5
    assert SEED_VOCABULARY.get(Entity.AUTHOR, "perspective").max_tags == 5


def test_a_proposal_never_takes_the_room_of_a_person_memory_can_add():
    evidence = {"perspective": ["First-Person", "Single POV", "Unreliable Narrator", "Present Tense"]}
    merged = merge.combine(
        evidence, {"perspective": ["Shifting Narrators"]}, {"perspective": ["Second-Person"]}, Entity.WORK
    )
    assert merged.tags["perspective"] == [
        StoredTag("First-Person", EVIDENCE),
        StoredTag("Single POV", EVIDENCE),
        StoredTag("Unreliable Narrator", EVIDENCE),
        StoredTag("Present Tense", EVIDENCE),
        StoredTag("Second-Person", MEMORY),
    ]


@pytest.mark.parametrize(
    ("entity", "evidence", "thin"),
    [
        # An audiobook edition has two fields: it is thin until both rest on evidence.
        (Entity.EDITION, {"performance_type": ["Full Cast"]}, True),
        (Entity.EDITION, {"performance_type": ["Full Cast"], "production_quality": ["Clean Audio"]}, False),
        (Entity.NARRATOR, {"pacing": ["Brisk"], "consistency": ["Steady"]}, True),
    ],
)
def test_thin_is_capped_at_the_number_of_fields_the_entity_has(entity, evidence, thin):
    assert merge.combine(evidence, {}, None, entity).thin is thin
    assert [merge.thin_threshold(n) for n in (0, 2, 7, 14)] == [1, 2, 5, 5]


@pytest.mark.parametrize(("evidence_fields", "thin"), [(4, True), (5, False)])
def test_thin_means_fewer_than_five_fields_from_evidence(evidence_fields, thin):
    names = [f.name for f in SEED_VOCABULARY.fields_for(Entity.WORK) if f.is_scale][:evidence_fields]
    evidence = {name: [SEED_VOCABULARY.get(Entity.WORK, name).approved_names[0]] for name in names}
    # Memory fills do not make a work less thin: thin is about web evidence.
    merged = merge.combine(evidence, {}, {"tone": ["Dark"], "style": ["Lyrical"]}, Entity.WORK)
    assert merged.coverage()[EVIDENCE] == evidence_fields
    assert merged.thin is thin
    assert merge.THIN_EVIDENCE_FIELDS == 5


def test_disagreements_list_only_fields_both_answered_and_skip_reviews_only_fields():
    rows = merge.disagreements(
        {"pacing": ["Brisk"], "tone": ["Dark"], "humor": ["Serious"]},
        {"pacing": ["Slow-Burn"], "tone": ["Dark"], "lexicon": ["Plain"]},
        Entity.WORK,
    )
    assert rows == [
        {"field": "pacing", "evidence": ["Brisk"], "memory": ["Slow-Burn"], "same": False, "steps": 2},
        {"field": "tone", "evidence": ["Dark"], "memory": ["Dark"], "same": True},
    ]
    edition = merge.disagreements(
        {"production_quality": ["Clean Audio"], "performance_type": ["Solo Narration"]},
        {"production_quality": ["Studio Polish"], "performance_type": ["Full Cast"]},
        Entity.EDITION,
    )
    assert [row["field"] for row in edition] == ["performance_type"]


def test_validation_result_carries_its_provenance():
    result = validate_scout_output({"pacing": "Brisk"}, Entity.WORK, provenance=MEMORY)
    assert result.provenance == "memory"
    assert result.to_dict()["provenance"] == "memory"
    assert validate_scout_output({"pacing": "Brisk"}, Entity.WORK).provenance is None
