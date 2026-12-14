"""Research and classify prompts, the evidence gate, and the additive StyleScout methods."""

import pytest

from agentic_librarian.scouts.grounded_llm import GroundedAnswer
from agentic_librarian.style_vocab import research
from agentic_librarian.style_vocab.prompts import build_classify_prompt
from agentic_librarian.style_vocab.research import ResearchNote, parse_research_note
from agentic_librarian.style_vocab.scout import EvidenceStyleScout
from agentic_librarian.style_vocab.vocabulary import SEED_FIELDS, SEED_VOCABULARY, Entity

NOTE = "Published 2010. Told in third person through several viewpoint characters.\nVERIFIED: true\nSOURCES: 4"
CLASSIFY = {entity: build_classify_prompt(entity, NOTE) for entity in Entity}

WORK_RESEARCH = research.build_work_research_prompt("The Way of Kings", ["Brandon Sanderson"], "The Stormlight Archive")
AUTHOR_RESEARCH = research.build_author_research_prompt("Brandon Sanderson")
NARRATOR_RESEARCH = research.build_narrator_research_prompt("Kate Reading")
EDITION_RESEARCH = research.build_edition_research_prompt(
    "The Way of Kings", ["Brandon Sanderson"], ["Kate Reading", "Michael Kramer"]
)
ALL_RESEARCH = {
    "work": WORK_RESEARCH,
    "author": AUTHOR_RESEARCH,
    "narrator": NARRATOR_RESEARCH,
    "edition": EDITION_RESEARCH,
}
AUDIO_RESEARCH = {"narrator": NARRATOR_RESEARCH, "edition": EDITION_RESEARCH}

_TAGS = [(f.entities[0], f.name, t.name, t.definition) for f in SEED_FIELDS for t in f.tags]
_NARRATOR_ONLY = sorted(
    {t.name for f in SEED_VOCABULARY.fields_for(Entity.NARRATOR) for t in f.tags}
    - {t.name for f in SEED_VOCABULARY.fields_for(Entity.WORK) for t in f.tags}
)


class _ScriptedLLM:
    """Answers research with a grounded answer and classification with fixed text."""

    def __init__(self, answer: GroundedAnswer, classify_text: str = '{"pacing": "Brisk"}'):
        self._answer = answer
        self._classify_text = classify_text
        self.research_prompts: list[str] = []
        self.classify_calls: list[tuple[str, bool]] = []

    def generate_with_grounding(self, prompt: str) -> GroundedAnswer:
        self.research_prompts.append(prompt)
        return self._answer

    def generate(self, prompt: str, grounded: bool = True) -> str:
        self.classify_calls.append((prompt, grounded))
        return self._classify_text


# --- classify prompt ---


@pytest.mark.parametrize(("entity", "field_name", "tag", "definition"), _TAGS)
def test_classify_prompt_offers_every_tag_of_its_entity_with_its_definition(entity, field_name, tag, definition):
    assert f"  - {tag}: {definition}" in CLASSIFY[entity]
    if entity is Entity.WORK:
        assert f"  - {tag}: {definition}" in CLASSIFY[Entity.AUTHOR]


@pytest.mark.parametrize("tag", _NARRATOR_ONLY)
def test_work_classify_prompt_offers_no_narrator_only_tag(tag):
    assert f"  - {tag}:" not in CLASSIFY[Entity.WORK]


@pytest.mark.parametrize("style_field", SEED_FIELDS, ids=lambda f: f"{f.entities[0].value}:{f.name}")
def test_each_field_states_how_many_tags_it_takes(style_field):
    if style_field.is_scale:
        choice = "choose one; listed from low to high"
    elif style_field.closed:
        choice = f"choose up to {style_field.max_tags}; a closed list: never add a tag of your own"
    else:
        choice = f"choose up to {style_field.max_tags}"
    assert f"{style_field.name} ({choice}):" in CLASSIFY[style_field.entities[0]]


def test_edition_and_narrator_classify_prompts_split_the_recording_fields():
    assert "production_quality (" in CLASSIFY[Entity.EDITION]
    assert "performance_type (" in CLASSIFY[Entity.EDITION]
    assert "consistency (" not in CLASSIFY[Entity.EDITION]
    assert "production_quality (" not in CLASSIFY[Entity.NARRATOR]
    assert "consistency (choose one; listed from low to high):" in CLASSIFY[Entity.NARRATOR]


@pytest.mark.parametrize("entity", list(Entity))
def test_classify_prompt_carries_the_note_and_the_evidence_only_rules(entity):
    prompt = CLASSIFY[entity]
    assert f"Evidence note:\n<<<\n{NOTE}\n>>>" in prompt
    assert "Use ONLY the evidence note" in prompt
    assert "leave that field empty" in prompt
    assert "An empty field is a correct answer; a guess is not." in prompt
    assert "ONE raw JSON object" in prompt
    assert "Never write a name of any kind" in prompt
    assert "Do not nest objects" in prompt


@pytest.mark.parametrize("forbidden", ["baseline", "usual", "typical of", "differ", "other books", "compared"])
def test_work_classify_prompt_never_asks_for_a_comparison_with_the_author(forbidden):
    # "usually"/"than" appear only inside the rule that bans them, quoted.
    body = build_classify_prompt(Entity.WORK, "A note.").replace('"mostly", "somewhat", "usually" or "than"', "")
    assert forbidden not in body.lower()


def test_classify_prompt_names_no_book_so_reputation_cannot_leak_in():
    prompt = build_classify_prompt(Entity.WORK, "A note with no title in it.")
    assert "Title:" not in prompt
    assert "Written by" not in prompt


# --- research prompts ---


@pytest.mark.parametrize("kind", list(ALL_RESEARCH))
def test_research_prompt_is_a_factual_search_question_with_a_verdict_footer(kind):
    prompt = ALL_RESEARCH[kind]
    opening = "Run this web search first: " if kind in AUDIO_RESEARCH else "Search the web and report what"
    assert prompt.startswith(opening)
    assert "VERIFIED: true or false" in prompt
    assert "SOURCES: the number of distinct web pages you actually drew on" in prompt
    assert "Do not fill gaps from memory" in prompt
    # A research prompt must not look like a tag-picking task: that is what stops the search.
    assert "choose one" not in prompt
    assert "JSON" not in prompt


def test_work_research_prompt_identifies_the_book_and_asks_for_identity_facts():
    assert '"The Way of Kings" by Brandon Sanderson (series: "The Stormlight Archive")' in WORK_RESEARCH
    assert "publication date" in WORK_RESEARCH
    assert "Point of view" in WORK_RESEARCH
    assert "(series:" not in research.build_work_research_prompt("Piranesi", ["Susanna Clarke"])


@pytest.mark.parametrize("source", ["Audible", "AudioFile Magazine", "Libro.fm", "r/audiobooks"])
def test_audio_research_prompts_name_listener_review_sources(source):
    assert source in NARRATOR_RESEARCH
    assert source in EDITION_RESEARCH


@pytest.mark.parametrize(
    ("kind", "first_search", "second_search"),
    [
        ("narrator", '"read by Kate Reading" Kirkus audiobook review', '"Kate Reading" narrator audiobook review'),
        (
            "edition",
            'Kirkus audiobook review "The Way of Kings" Brandon Sanderson read by Kate Reading, Michael Kramer',
            '"The Way of Kings" audiobook Kate Reading, Michael Kramer review',
        ),
    ],
)
def test_audio_research_opens_with_the_exact_kirkus_search_then_a_general_review_search(
    kind, first_search, second_search
):
    """On 2.5 Flash a prompt that opens with the exact search fires it far more often (the
    discriminator trial: about 36% to 64% of calls). AudioFile's review archive now lives on
    kirkusreviews.com, whose audiobook review pages are titled "by <author> ; read by
    <narrator>", so the first search names Kirkus and "read by" (GH #214)."""
    prompt = AUDIO_RESEARCH[kind]
    first_line, rest = prompt.split("\n", 1)
    assert first_line == f"Run this web search first: {first_search}"
    assert "\n\nThen run at least one more web search for listener reviews or discussion of " in f"\n{rest}"
    assert f"for example: {second_search}\n" in rest
    assert "Kirkus Reviews now publishes AudioFile Magazine's audiobook reviews" in rest


@pytest.mark.parametrize("kind", list(AUDIO_RESEARCH))
def test_audio_research_asks_for_short_quotes_from_the_pages(kind):
    assert "quote its words in quotation marks (a few words, at most one sentence)" in AUDIO_RESEARCH[kind]


def test_edition_research_asks_about_every_casting_the_performance_types_name():
    """The classifier can only tag what the note reports: Multicast, Dramatized, AI Narration
    and Abridged (PR #218) need the research to look for them."""
    for phrase in (
        "two narrators splitting sections",
        "three or more narrators sharing the book",
        "a full cast",
        "an audio drama adapted from the book",
        "a synthetic or AI voice",
        "read by the author",
    ):
        assert phrase in EDITION_RESEARCH
    # Nearly every listing says "Unabridged"; reported as a finding it would count as a
    # style finding and stop the review retry, so only an abridged recording is reported.
    assert (
        '- Abridged: whether this recording is a shortened version. Report this only if a source says it is abridged; "not found" otherwise.'
        in EDITION_RESEARCH
    )


@pytest.mark.parametrize(
    ("entity", "missed", "reviews", "call", "problem", "search"),
    [
        (
            Entity.NARRATOR,
            True,
            False,
            2,
            "did not run a web search, so it cannot be used",
            '"read by Kate Reading" audiobook review',
        ),
        (
            Entity.NARRATOR,
            True,
            False,
            3,
            "did not run a web search, so it cannot be used",
            '"Kate Reading" audiobook narrator',
        ),
        (
            Entity.NARRATOR,
            False,
            True,
            2,
            "found nothing about the narration or production",
            '"Kate Reading" narrator review voices',
        ),
        (
            Entity.NARRATOR,
            True,
            True,
            3,
            "did not run a web search, so it cannot be used",
            '"Kate Reading" narrator review voices',
        ),
        (
            Entity.EDITION,
            True,
            False,
            2,
            "did not run a web search, so it cannot be used",
            '"Dune" audiobook read by Scott Brick, Euan Morton review',
        ),
        (
            Entity.EDITION,
            True,
            False,
            3,
            "did not run a web search, so it cannot be used",
            '"Dune" Frank Herbert audiobook',
        ),
        (
            Entity.EDITION,
            False,
            True,
            2,
            "found nothing about the narration or production",
            '"Dune" audiobook Scott Brick, Euan Morton narration review',
        ),
    ],
)
def test_narration_retry_names_the_exact_search_to_run(entity, missed, reviews, call, problem, search):
    """A retry that names an exact query recovered most missed searches in the discriminator
    trial; the generic retries name none, and the review retry's example is a book's writing."""
    values = (
        research.narrator_retry_values("Kate Reading")
        if entity is Entity.NARRATOR
        else research.edition_retry_values("Dune", ["Frank Herbert"], ["Scott Brick", "Euan Morton"])
    )
    text = research.build_narration_retry(entity, values, missed=missed, reviews=reviews, call=call)
    assert text == (
        f"IMPORTANT: your previous answer {problem}. Run this exact web search now, before anything else: {search}\n"
        "Answer the request below from the pages your searches return.\n\n"
    )


def test_narration_retry_substitutes_a_name_once():
    values = research.narrator_retry_values("{title} {name}")
    text = research.build_narration_retry(Entity.NARRATOR, values, missed=True, reviews=False, call=2)
    assert '"read by {title} {name}" audiobook review' in text


def test_audio_research_reports_quality_and_consistency_only_from_reviews():
    assert "narrated by Kate Reading, Michael Kramer" in EDITION_RESEARCH
    assert 'Report this only if reviews say something about it; "not found" otherwise.' in EDITION_RESEARCH
    assert "Report this only if reviews say something about it." in NARRATOR_RESEARCH
    assert "across several titles" in NARRATOR_RESEARCH


# --- the evidence gate ---


@pytest.mark.parametrize(
    ("text", "queries", "uris", "verified", "sources", "fired", "enough", "shortfall"),
    [
        ("Note.\nVERIFIED: true\nSOURCES: 4", ["q"], ["a", "b"], True, 2, True, True, None),
        # The provider's count wins over the model's claim.
        ("Note.\nVERIFIED: true\nSOURCES: 9", ["q"], [], True, 0, True, False, "no sources"),
        # The tool was offered and not used: the note is from memory, whatever it claims.
        ("Note.\nVERIFIED: true\nSOURCES: 5", [], [], True, 0, False, False, "search did not fire"),
        ("Note.\nVERIFIED: false\nSOURCES: 3", ["q"], ["a"], False, 1, True, False, "not verified"),
        ("Note with no footer.", ["q"], ["a"], None, 1, True, False, "no verdict line"),
        # A provider that cannot report searches: fall back to the model's own lines.
        ("Note.\nVERIFIED: true\nSOURCES: 3", None, None, True, 3, None, True, None),
        ("Note.\nVERIFIED: true\nSOURCES: 0", None, None, True, 0, None, False, "no sources"),
        ("Note.\nVERIFIED: true", None, None, True, 0, None, False, "no sources"),
        ("**VERIFIED:** Yes\n**SOURCES:** 6", ["q"], ["a"], True, 1, True, True, None),
        ("verified: TRUE\nsources: 2", ["q"], ["a"], True, 1, True, True, None),
        # The footer is the verdict: a later line overrides an earlier one.
        ("VERIFIED: true\nmore text\nVERIFIED: false\nSOURCES: 2", ["q"], ["a"], False, 1, True, False, "not verified"),
        ("", ["q"], ["a"], None, 1, True, False, "no verdict line"),
    ],
)
def test_research_note_gate(text, queries, uris, verified, sources, fired, enough, shortfall):
    note = parse_research_note(text, queries, uris)
    assert note.verified is verified
    assert note.source_count == sources
    assert note.search_fired is fired
    assert note.enough_evidence is enough
    assert note.shortfall == shortfall


# --- scout methods ---


def test_research_methods_send_their_prompt_and_carry_the_grounding_record():
    llm = _ScriptedLLM(GroundedAnswer(NOTE, ("way of kings review",), ("https://a", "https://b")))
    scout = EvidenceStyleScout(api_key="fake-key", llm=llm)
    notes = [
        scout.research_work_style("The Way of Kings", ["Brandon Sanderson"], "The Stormlight Archive"),
        scout.research_author_style("Brandon Sanderson"),
        scout.research_narrator_style("Kate Reading"),
        scout.research_edition_style("The Way of Kings", ["Brandon Sanderson"], ["Kate Reading", "Michael Kramer"]),
    ]
    assert llm.research_prompts == [WORK_RESEARCH, AUTHOR_RESEARCH, NARRATOR_RESEARCH, EDITION_RESEARCH]
    assert llm.classify_calls == []
    assert notes[0] == ResearchNote(NOTE, True, 4, ("way of kings review",), 2)
    assert all(note.enough_evidence for note in notes)


class _SequenceLLM:
    """Answers each research call with the next scripted answer (the last one repeats)."""

    def __init__(self, answers: list[GroundedAnswer]):
        self._answers = answers
        self.research_prompts: list[str] = []

    def generate_with_grounding(self, prompt: str) -> GroundedAnswer:
        self.research_prompts.append(prompt)
        return self._answers[min(len(self.research_prompts), len(self._answers)) - 1]

    def generate(self, prompt: str, grounded: bool = True) -> str:
        raise AssertionError("research only")


_NOT_FIRED = GroundedAnswer("- Speed of delivery: brisk\nVERIFIED: true\nSOURCES: 2", (), ())
_NOTHING = GroundedAnswer("- Speed of delivery: not found\nVERIFIED: true\nSOURCES: 2", ("q",), ("https://a",))
_FOUND = GroundedAnswer('- Speed of delivery: "brisk"\nVERIFIED: true\nSOURCES: 2', ("q2",), ("https://a", "https://b"))
_RETRY = research.NARRATION_RETRY_PROMPT


def _narration_retry(entity: Entity, *, missed: bool, reviews: bool, call: int) -> str:
    values = (
        research.narrator_retry_values("Kate Reading")
        if entity is Entity.NARRATOR
        else research.edition_retry_values(
            "The Way of Kings", ["Brandon Sanderson"], ["Kate Reading", "Michael Kramer"]
        )
    )
    return research.build_narration_retry(entity, values, missed=missed, reviews=reviews, call=call)


def _research_audio(scout: EvidenceStyleScout, entity: Entity) -> ResearchNote:
    if entity is Entity.NARRATOR:
        return scout.research_narrator_style("Kate Reading")
    return scout.research_edition_style("The Way of Kings", ["Brandon Sanderson"], ["Kate Reading", "Michael Kramer"])


@pytest.mark.parametrize("entity", [Entity.NARRATOR, Entity.EDITION])
@pytest.mark.parametrize(
    ("answers", "retries", "findings"),
    [
        ([_FOUND], [], 1),
        (
            [_NOT_FIRED, _NOT_FIRED, _FOUND],
            [{"missed": True, "reviews": False, "call": 2}, {"missed": True, "reviews": False, "call": 3}],
            1,
        ),
        ([_NOTHING, _FOUND], [{"missed": False, "reviews": True, "call": 2}], 1),
        (
            [_NOTHING, _NOT_FIRED, _FOUND],
            [{"missed": False, "reviews": True, "call": 2}, {"missed": True, "reviews": True, "call": 3}],
            1,
        ),
        # The retry found nothing either: the first verified note is kept.
        ([_NOTHING, _NOTHING], [{"missed": False, "reviews": True, "call": 2}], 0),
    ],
)
def test_narrator_and_edition_retries_name_an_exact_search_and_are_recorded(entity, answers, retries, findings):
    llm = _SequenceLLM(answers)
    note = _research_audio(EvidenceStyleScout(api_key="fake-key", llm=llm), entity)
    first = NARRATOR_RESEARCH if entity is Entity.NARRATOR else EDITION_RESEARCH
    assert llm.research_prompts == [first] + [_narration_retry(entity, **retry) + first for retry in retries]
    assert note.attempts == len(llm.research_prompts)
    assert note.retry_prompts == ((_RETRY,) if retries else ())
    assert note.style_findings == findings
    assert note.enough_evidence


@pytest.mark.parametrize("entity", [Entity.NARRATOR, Entity.EDITION])
@pytest.mark.parametrize(
    ("answers", "enough", "shortfall"),
    [
        ([_NOT_FIRED, _NOT_FIRED, _NOT_FIRED], False, "search did not fire"),
        ([_NOT_FIRED, _NOT_FIRED, _NOTHING], True, None),
    ],
)
def test_the_last_call_builds_no_retry_for_a_call_that_will_not_be_made(entity, answers, enough, shortfall):
    """After the third call nothing is retried, so no fourth search is asked for (there is
    none written for a fourth call)."""
    llm = _SequenceLLM(answers)
    note = _research_audio(EvidenceStyleScout(api_key="fake-key", llm=llm), entity)
    assert len(llm.research_prompts) == 3
    assert (note.attempts, note.retry_prompts) == (3, (_RETRY,))
    assert (note.enough_evidence, note.shortfall) == (enough, shortfall)


@pytest.mark.parametrize("research_call", ["work", "author"])
def test_books_and_authors_keep_the_generic_retries(research_call):
    llm = _SequenceLLM([_NOT_FIRED, _NOTHING, _FOUND])
    scout = EvidenceStyleScout(api_key="fake-key", llm=llm)
    note = (
        scout.research_work_style("The Way of Kings", ["Brandon Sanderson"], "The Stormlight Archive")
        if research_call == "work"
        else scout.research_author_style("Brandon Sanderson")
    )
    first = ALL_RESEARCH[research_call]
    assert llm.research_prompts == [
        first,
        research.FIRMER_INSTRUCTION + first,
        research.REVIEWS_INSTRUCTION + first,
    ]
    assert note.retry_prompts == (research.RETRY_SEARCH_PROMPT, research.RETRY_REVIEWS_PROMPT)


def test_classify_sends_only_the_note_ungrounded_and_returns_raw_json():
    raw_text = '{"pacing": "Brisk", "James Patterson": {"tone": ["Dark"]}}'
    llm = _ScriptedLLM(GroundedAnswer(NOTE, ("q",), ("https://a",)), raw_text)
    scout = EvidenceStyleScout(api_key="fake-key", llm=llm)
    note = scout.research_work_style("The Way of Kings", ["Brandon Sanderson"])
    out = scout.classify_style_evidence(Entity.WORK, note)
    # Returned untouched: the nested key is NOT hoisted the way _flatten_style_map would.
    assert out == {"pacing": "Brisk", "James Patterson": {"tone": ["Dark"]}}
    assert llm.classify_calls == [(CLASSIFY[Entity.WORK], False)]


@pytest.mark.parametrize(
    "answer",
    [
        GroundedAnswer(NOTE, (), ()),
        GroundedAnswer("I cannot verify this book exists.\nVERIFIED: false\nSOURCES: 0", ("q",), ()),
        GroundedAnswer("Confident prose with no verdict.", ("q",), ("https://a",)),
    ],
)
def test_classify_refuses_a_note_without_evidence_and_makes_no_call(answer):
    llm = _ScriptedLLM(answer)
    scout = EvidenceStyleScout(api_key="fake-key", llm=llm)
    note = scout.research_work_style("A Book Released Last Week", ["New Author"])
    assert scout.classify_style_evidence(Entity.WORK, note) is None
    assert llm.classify_calls == []


@pytest.mark.parametrize("text", ["", "The evidence is thin.", '["Brisk"]'])
def test_unparseable_classification_returns_none(text):
    llm = _ScriptedLLM(GroundedAnswer(NOTE, ("q",), ("https://a",)), text)
    scout = EvidenceStyleScout(api_key="fake-key", llm=llm)
    note = scout.research_work_style("Piranesi", ["Susanna Clarke"])
    assert scout.classify_style_evidence(Entity.WORK, note) is None


@pytest.mark.parametrize(
    ("kind", "line"),
    [
        ("work", "YEAR: the year of first publication, or unknown"),
        ("work", "SERIES: the series name, or none"),
        ("work", "SERIES_POSITION: this book's number in the series, or none"),
        ("author", "KNOWN_WORKS: up to five of their best-known books, as Title (year); Title (year)"),
        ("narrator", "KNOWN_RECORDINGS: up to five audiobooks they narrated, as Title; Title"),
    ],
)
def test_research_prompts_ask_for_the_identity_facts_the_memory_gate_compares(kind, line):
    assert line in ALL_RESEARCH[kind]


def test_research_note_carries_the_identity_facts_from_its_footer():
    note = parse_research_note(
        "Body.\nYEAR: 2010\nSERIES: The Stormlight Archive\nSERIES_POSITION: 1\nVERIFIED: true\nSOURCES: 3",
        ["q"],
        ["u"],
    )
    assert (note.facts.year, note.facts.series, note.facts.position) == (2010, "The Stormlight Archive", 1.0)
    assert note.attempts == 1
