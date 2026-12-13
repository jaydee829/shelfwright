"""Research answers in JSON (the preserved, inactive JSON prompts), beside the line format.

The scout sends the line-format prompts; the JSON prompts are kept for the model upgrade
review (GH #193, ADR-080). Either kind of answer must parse (JSON first, the line parser
otherwise), and the evidence gate rests on the provider's grounding record either way.
"""

from __future__ import annotations

import json
import re

import pytest

from agentic_librarian.scouts.grounded_llm import GroundedAnswer
from agentic_librarian.style_vocab import prompt_store, research
from agentic_librarian.style_vocab.memory import GateVerdict, memory_gate, parse_memory_probe
from agentic_librarian.style_vocab.prompts import build_classify_prompt
from agentic_librarian.style_vocab.research import IdentityFacts, ResearchNote, parse_research_note
from agentic_librarian.style_vocab.scout import EvidenceStyleScout
from agentic_librarian.style_vocab.vocabulary import Entity


def _point(point: str, status: str = "found", finding: str = "", sources: list[str] | None = None) -> dict:
    return {"point": point, "status": status, "finding": finding, "sources": sources or []}


def _answer(**fields) -> str:
    body = {
        "year": 2011,
        "series": "none",
        "series_position": None,
        "style_points": [
            _point("Tense", finding="Past tense throughout.", sources=["https://reviews.example/a"]),
            _point("Pace", finding="Brisk, short chapters.", sources=["https://reviews.example/b"]),
            _point("Humor", "not_found"),
        ],
        "verified": True,
        "source_count": 4,
    }
    body.update(fields)
    return json.dumps(body, indent=2)


GROUNDED = (("the book review writing style", "the book publication date"), ("https://a", "https://b", "https://c"))


def _note(text: str, queries=GROUNDED[0], uris=GROUNDED[1]) -> ResearchNote:
    return parse_research_note(text, queries, uris)


# --- reading a JSON answer ---


@pytest.mark.parametrize(
    "wrap",
    [
        lambda body: body,
        lambda body: f"```json\n{body}\n```",
        lambda body: f"```\n{body}\n```",
        lambda body: f"Here is what the sources say.\n\n{body}",
        lambda body: f"{body}\n\nI hope this helps; the reviews were consistent.",
        lambda body: f"Sure.\n```json\n{body}\n```\nLet me know if you need more.",
    ],
    ids=["raw", "json_fence", "bare_fence", "leading_prose", "trailing_prose", "fence_and_prose"],
)
def test_a_json_answer_is_read_through_fences_and_surrounding_prose(wrap):
    text = wrap(_answer())
    note = _note(text)
    assert note.answer is not None
    assert note.text == text.strip()  # stored as the model wrote it
    assert note.verified is True
    assert note.stated_sources == 4
    assert note.search_queries == GROUNDED[0]
    assert note.grounding_sources == 3
    assert note.facts == IdentityFacts(year=2011, series=None, series_stated=True)
    assert note.style_findings == 2
    assert note.enough_evidence is True
    assert note.shortfall is None
    assert note.attempts == 1
    assert note.retry_prompts == ()
    assert [p.sources for p in note.answer.style_points] == [
        ["https://reviews.example/a"],
        ["https://reviews.example/b"],
        [],
    ]


@pytest.mark.parametrize(
    ("points", "expected"),
    [
        ([_point("Tense", finding="Past tense.")], 1),
        # Found, but nothing said: not a finding (the line format counts "- Tense:" the same way).
        ([_point("Tense", finding="")], 0),
        ([_point("Tense", finding="   ")], 0),
        ([_point("Tense", finding="Not found.")], 0),
        ([_point("Tense", finding="unknown")], 0),
        # The status decides: a finding under not_found is not counted.
        ([_point("Tense", "not_found", "Reviews hint at present tense.")], 0),
        ([_point("Tense", "Not Found", "x"), _point("Pace", "FOUND", "Brisk.")], 1),
        ([_point("Tense", "not-found", "x"), _point("Pace", " found ", "Brisk.")], 1),
        # A status outside found / not_found is not trusted as a finding.
        ([_point("Tense", "partially found", "Some present tense.")], 0),
        ([_point("Tense", None, "Past tense.")], 0),
        # Every point "not_found": the reviews retry's trigger.
        ([_point("Tense", "not_found"), _point("Pace", "not_found")], 0),
        # No points to count: None, like an answer in prose.
        ([], None),
    ],
)
def test_style_findings_count_found_points_with_something_said(points, expected):
    assert _note(_answer(style_points=points)).style_findings == expected


def test_missing_optional_fields_leave_their_facts_absent():
    text = json.dumps({"verified": True, "style_points": [_point("Tense", finding="Past.")]})
    note = _note(text)
    assert note.answer is not None
    assert note.facts == IdentityFacts()
    assert note.stated_sources is None
    assert note.style_findings == 1
    # The provider's sources stand in for the missing count, as for a line note with no SOURCES line.
    assert note.source_count == 3
    assert note.enough_evidence is True


def test_a_point_with_only_a_name_reads_as_not_found():
    note = _note(json.dumps({"verified": True, "style_points": [{"point": "Tense"}]}))
    (point,) = note.answer.style_points
    assert (point.status, point.finding, point.sources) == ("not_found", "", [])
    assert note.style_findings == 0


@pytest.mark.parametrize(
    ("fields", "verified", "sources"),
    [
        ({"verified": "true", "source_count": "5"}, True, 5),
        ({"verified": "yes", "source_count": "6 pages"}, True, 6),
        # The line parser reads "SOURCES: about 6" as no count, and so does the JSON reader.
        ({"verified": "Yes.", "source_count": "about 6"}, True, None),
        ({"verified": "false", "source_count": 0}, False, 0),
        ({"verified": "maybe", "source_count": None}, None, None),
        ({"verified": None, "source_count": "several"}, None, None),
    ],
)
def test_the_verdict_and_count_tolerate_strings_as_the_line_parser_does(fields, verified, sources):
    note = _note(_answer(**fields), None, None)
    assert note.answer is not None
    assert (note.verified, note.stated_sources) == (verified, sources)


# --- what is not a JSON answer ---


_LINE_NOTE = (
    "The book was first published in 2011 and is a standalone.\n\n"
    "- Point of view: first person, a single narrator\n"
    "- Tense: past\n"
    "- Prose: not found\n"
    "- Pace: brisk, short chapters\n\n"
    "YEAR: 2011\nSERIES: none\nSERIES_POSITION: none\nVERIFIED: true\nSOURCES: 5"
)


def test_a_stored_line_format_note_parses_exactly_as_before():
    note = _note(_LINE_NOTE)
    assert note == ResearchNote(
        text=_LINE_NOTE,
        verified=True,
        stated_sources=5,
        search_queries=GROUNDED[0],
        grounding_sources=3,
        facts=IdentityFacts(year=2011, series=None, series_stated=True),
        attempts=1,
    )
    assert note.answer is None
    assert note.style_findings == 3
    assert note.evidence_text == _LINE_NOTE


@pytest.mark.parametrize(
    "text",
    [
        # A stray JSON object that is not a research answer (no verdict, no style points).
        _LINE_NOTE.replace("- Tense: past", '- Tense: past (a reviewer quoted {"tense": "past"})'),
        # JSON that is not an object.
        '["Tense", "Pace"]\nVERIFIED: true\nSOURCES: 2',
        # A stray object that does carry a research key, inside a note with its own verdict lines.
        _LINE_NOTE.replace(
            "- Tense: past", '- Tense: past (the blurb\'s data: {"verified": false, "style_points": []})'
        ),
    ],
    ids=["stray_object", "json_list", "stray_object_with_research_keys"],
)
def test_json_that_is_not_a_research_answer_falls_back_to_the_line_parser(text):
    note = _note(text)
    assert note.answer is None
    assert note.verified is True
    assert note.evidence_text == note.text


_TRUNCATED = '```json\n{\n  "year": 2011,\n  "series": "none",\n  "verified": true,\n  "style_points": [\n    {"point": "Tense", "status": "fou'
_TRAILING_COMMA = '{"verified": true, "source_count": 3, "style_points": [{"point": "Tense", "status": "found", "finding": "Past."},],}'
_WRONG_SHAPE = '{"verified": true, "style_points": "Tense: past; Pace: brisk"}'


@pytest.mark.parametrize(
    ("text", "verified"),
    [
        # A cut-off answer: no JSON object, and the line parser reads the "verified" line it can see.
        (_TRUNCATED, True),
        # Not valid JSON / not the schema: the line parser still reads the "verified" key's line,
        # as it would have read the same answer before JSON prompts existed.
        (_TRAILING_COMMA, True),
        (_WRONG_SHAPE, True),
        ("A confident paragraph about the book's brisk pace and dry humor.", None),
    ],
    ids=["truncated", "trailing_comma", "wrong_shape", "prose"],
)
def test_an_answer_that_is_neither_json_nor_lines_is_read_by_the_line_parser(text, verified):
    """Unreadable JSON is treated like any other answer without point lines: whatever verdict
    the line parser can read, no findings to count (None), so no reviews retry is triggered."""
    note = _note(text)
    assert note.answer is None
    assert note.verified is verified
    assert note.style_findings is None
    assert note.evidence_text == note.text
    if verified is None:
        assert (note.enough_evidence, note.shortfall) == (False, research.NO_VERDICT_LINE)


# --- the evidence gate does not loosen ---


@pytest.mark.parametrize(
    ("text", "queries", "uris", "enough", "shortfall"),
    [
        (_answer(), ["q"], ["https://a"], True, None),
        # Sources the model names, per point or as a count, never stand in for the provider's record.
        (_answer(source_count=9), ["q"], [], False, research.NO_SOURCES),
        # The tool did not fire: the answer is memory, whatever it cites.
        (_answer(), [], [], False, research.SEARCH_DID_NOT_FIRE),
        (_answer(verified=False), ["q"], ["https://a"], False, research.NOT_VERIFIED),
        (
            json.dumps({"style_points": [_point("Tense", finding="Past.")]}),
            ["q"],
            ["u"],
            False,
            research.NO_VERDICT_LINE,
        ),
        # A provider that cannot report: the model's own count, as for a line note. Per-point
        # URLs are not a count.
        (_answer(), None, None, True, None),
        (_answer(source_count=None), None, None, False, research.NO_SOURCES),
        (_answer(source_count=0), None, None, False, research.NO_SOURCES),
    ],
)
def test_the_grounding_record_stays_authoritative_for_json_answers(text, queries, uris, enough, shortfall):
    note = parse_research_note(text, queries, uris)
    assert note.answer is not None
    assert note.enough_evidence is enough
    assert note.shortfall == shortfall


# --- identity facts: the same facts read the same in either format ---


_FACT_CASES = [
    (
        "YEAR: 2020\nSERIES: The Locked Tomb\nSERIES_POSITION: 2",
        {"year": 2020, "series": "The Locked Tomb", "series_position": 2},
        IdentityFacts(2020, "The Locked Tomb", True, 2.0),
    ),
    (
        "YEAR: 2023\nSERIES: none\nSERIES_POSITION: none",
        {"year": 2023, "series": "none", "series_position": None},
        None,
    ),
    ("YEAR: 2023\nSERIES: standalone", {"year": "2023", "series": "Standalone"}, None),
    ("YEAR: unknown\nSERIES: unknown", {"year": None, "series": "unknown"}, IdentityFacts()),
    ("SERIES_POSITION: 1.5", {"series_position": 1.5}, IdentityFacts(position=1.5)),
    ("SERIES_POSITION: 17", {"series_position": "17"}, None),
    ("YEAR: first published 1937", {"year": "first published 1937"}, IdentityFacts(year=1937)),
    (
        "KNOWN_WORKS: Gideon the Ninth (2019); Harrow the Ninth (2020); Untitled",
        {
            "known_works": [
                {"title": "Gideon the Ninth", "year": 2019},
                {"title": "Harrow the Ninth", "year": 2020},
                {"title": "Untitled", "year": None},
            ]
        },
        IdentityFacts(titles=(("Gideon the Ninth", 2019), ("Harrow the Ninth", 2020), ("Untitled", None))),
    ),
    # Titles written the line way inside the JSON list read the same.
    (
        "KNOWN_WORKS: Gideon the Ninth (2019); Untitled",
        {"known_works": ["Gideon the Ninth (2019)", {"title": "Untitled"}]},
        None,
    ),
    (
        "KNOWN_RECORDINGS: Book One; Book Two",
        {"known_recordings": ["Book One", {"title": "Book Two"}]},
        IdentityFacts(titles=(("Book One", None), ("Book Two", None))),
    ),
    ("NARRATORS: Moira Quirk; Someone Else", {"narrators": ["Moira Quirk", " Someone Else "]}, None),
]


@pytest.mark.parametrize(("lines", "fields", "expected"), _FACT_CASES)
def test_identity_facts_are_identical_from_lines_and_from_json(lines, fields, expected):
    line_note = _note(f"Body.\n{lines}\nVERIFIED: true\nSOURCES: 3")
    json_note = _note(json.dumps({"verified": True, "source_count": 3, "style_points": [], **fields}))
    assert json_note.answer is not None and line_note.answer is None
    assert json_note.facts == line_note.facts
    if expected is not None:
        assert json_note.facts == expected


def test_a_null_series_is_not_a_statement_that_the_book_is_standalone():
    """The gate fails closed on a missing series; null could mean unknown, so it is not "none"."""
    assert _note(_answer(series=None)).facts.series_stated is False
    assert _note(_answer(series="none")).facts.series_stated is True


_WORK_PROBES = [
    "KNOWN: true\nYEAR: 2020\nSERIES: The Locked Tomb\nSERIES_POSITION: 2",
    "KNOWN: true\nYEAR: 2021\nSERIES: Locked Tomb series\nSERIES_POSITION: 3",
    "KNOWN: true\nYEAR: 2020\nSERIES: The Locked Tomb\nSERIES_POSITION: 4",
    "KNOWN: true\nYEAR: 2017\nSERIES: The Locked Tomb",
    "KNOWN: true\nYEAR: 2020\nSERIES: none",
    "KNOWN: true\nYEAR: 2020",
    "KNOWN: false",
]
_WORK_RESEARCH = [
    (
        "YEAR: 2020\nSERIES: The Locked Tomb\nSERIES_POSITION: 2",
        {"year": 2020, "series": "The Locked Tomb", "series_position": 2},
    ),
    ("YEAR: 2020\nSERIES: none", {"year": 2020, "series": "none"}),
    ("SERIES: The Locked Tomb", {"series": "The Locked Tomb"}),
    ("YEAR: 2020", {"year": 2020}),
]


def _both(lines: str, fields: dict, body: str = "Reviews describe the book.") -> tuple[ResearchNote, ResearchNote]:
    line_note = _note(f"{body}\n{lines}\nVERIFIED: true\nSOURCES: 3")
    points = [_point("Overview", finding=body)]
    json_note = _note(json.dumps({**fields, "style_points": points, "verified": True, "source_count": 3}))
    return line_note, json_note


@pytest.mark.parametrize("probe_text", _WORK_PROBES)
@pytest.mark.parametrize(("lines", "fields"), _WORK_RESEARCH)
def test_the_work_gate_gives_the_same_verdict_for_either_format(lines, fields, probe_text):
    line_note, json_note = _both(lines, fields)
    probe = parse_memory_probe(probe_text)
    assert memory_gate(Entity.WORK, probe, json_note) == memory_gate(Entity.WORK, probe, line_note)


_TITLE_PROBES = [
    ("KNOWN: true\nKNOWN_WORKS: Gideon the Ninth (2019); Nona the Ninth (2022)", True),
    ("KNOWN: true\nKNOWN_WORKS: gideon the ninth; The Harrow the Ninth!", True),
    ("KNOWN: true\nKNOWN_WORKS: Gideon the Ninth (2012); Nona the Ninth (2022)", False),
    ("KNOWN: true\nKNOWN_WORKS: Gideon the Ninth; Princess Floralinda and the Forty-Flight Tower", True),
    ("KNOWN: true\nKNOWN_WORKS: Gideon the Ninth; Some Other Book", False),
    ("KNOWN: true", False),
]


@pytest.mark.parametrize(("probe_text", "passes"), _TITLE_PROBES)
@pytest.mark.parametrize("entity", [Entity.AUTHOR, Entity.NARRATOR])
def test_the_title_gates_give_the_same_verdict_for_either_format(entity, probe_text, passes):
    key = "KNOWN_WORKS" if entity is Entity.AUTHOR else "KNOWN_RECORDINGS"
    titles = [("Gideon the Ninth", 2019), ("Harrow the Ninth", 2020), ("Nona the Ninth", 2022)]
    lines = f"{key}: " + "; ".join(f"{t} ({y})" for t, y in titles)
    fields = {key.lower(): [{"title": t, "year": y} for t, y in titles]}
    # A title named only in a finding counts, from the JSON note's findings as from the line note's body.
    body = "The reviews praise Princess Floralinda and the Forty-Flight Tower."
    line_note, json_note = _both(lines, fields, body)
    probe = parse_memory_probe(probe_text.replace("KNOWN_WORKS", key))
    verdict = memory_gate(entity, probe, json_note)
    assert verdict == memory_gate(entity, probe, line_note)
    if entity is Entity.AUTHOR:
        assert verdict.passed is passes


def test_a_json_key_is_not_mistaken_for_a_title_named_in_the_note():
    """The JSON note's own key words ("status", "finding", ...) are not text the sources wrote."""
    note = _note(_answer(known_works=[{"title": "Gideon the Ninth", "year": 2019}]))
    probe = parse_memory_probe("KNOWN: true\nKNOWN_WORKS: Gideon the Ninth; Finding")
    assert memory_gate(Entity.AUTHOR, probe, note) == GateVerdict(
        False, "only 1 of memory's titles appear in the research (need 2)"
    )


# --- the note the classifier reads ---


def test_a_json_note_is_rendered_for_the_classifier_in_the_line_format():
    note = _note(
        _answer(
            year=2010,
            series="The Stormlight Archive",
            series_position=1,
            style_points=[
                _point("Point of view", finding="Rotating third-person\nviewpoints.", sources=["https://x"]),
                _point("Tense", finding=""),
                _point("Humor", "not_found", "a stray remark"),
            ],
        )
    )
    assert note.evidence_text == (
        "- Point of view: Rotating third-person viewpoints.\n"
        "- Tense: not found\n"
        "- Humor: not found\n"
        "\n"
        "YEAR: 2010\n"
        "SERIES: The Stormlight Archive\n"
        "SERIES_POSITION: 1\n"
        "VERIFIED: true\n"
        "SOURCES: 4"
    )


@pytest.mark.parametrize(
    "fields",
    [
        {},
        {"year": None, "series": None, "series_position": None},
        {"verified": False, "source_count": None},
        {"known_works": [{"title": "Gideon the Ninth", "year": 2019}, "Untitled"]},
        {"known_recordings": ["Book One", "Book Two"]},
        {"narrators": ["Moira Quirk", "Someone Else"], "year": 2021},
        {"style_points": []},
        {"style_points": [_point("Tense", "not_found"), _point("Pace", finding="Unknown")]},
    ],
)
def test_the_rendered_note_reads_back_to_the_same_verdict_facts_and_findings(fields):
    json_note = _note(_answer(**fields))
    line_note = _note(json_note.evidence_text)
    assert line_note.answer is None
    assert (line_note.verified, line_note.stated_sources, line_note.facts, line_note.style_findings) == (
        json_note.verified,
        json_note.stated_sources,
        json_note.facts,
        json_note.style_findings,
    )


class _ScriptedLLM:
    def __init__(self, answers, classify_text='{"pacing": "Brisk"}'):
        self._answers = list(answers)
        self._classify_text = classify_text
        self.research_prompts: list[str] = []
        self.classify_calls: list[tuple[str, bool]] = []

    def generate_with_grounding(self, prompt):
        self.research_prompts.append(prompt)
        return self._answers[min(len(self.research_prompts), len(self._answers)) - 1]

    def generate(self, prompt, grounded=True):
        self.classify_calls.append((prompt, grounded))
        return self._classify_text


def test_the_classifier_gets_the_rendered_note_and_the_record_keeps_the_raw_answer():
    raw = f"```json\n{_answer()}\n```"
    llm = _ScriptedLLM([GroundedAnswer(raw, ("q",), ("https://a",))])
    scout = EvidenceStyleScout(api_key="fake-key", llm=llm)
    note = scout.research_work_style("A Book", ["An Author"])
    assert scout.classify_style_evidence(Entity.WORK, note) == {"pacing": "Brisk"}
    assert llm.classify_calls == [(build_classify_prompt(Entity.WORK, note.evidence_text), False)]
    assert "```" not in llm.classify_calls[0][0] and '"status"' not in llm.classify_calls[0][0]
    assert note.text == raw


# --- the scout's retries with JSON answers ---


_JSON_NOTHING = GroundedAnswer(
    _answer(style_points=[_point("Tense", "not_found"), _point("Pace", "not_found")]), ("q",), ("https://a",)
)
_JSON_FOUND = GroundedAnswer(_answer(), ("q review writing style",), ("https://a", "https://b"))
_JSON_NOT_FIRED = GroundedAnswer(_answer(), (), ())


@pytest.mark.parametrize(
    ("answers", "calls", "findings", "attempts", "retries"),
    [
        ([_JSON_FOUND], 1, 2, 1, ()),
        ([_JSON_NOTHING, _JSON_FOUND], 2, 2, 2, ("research_retry_reviews",)),
        ([_JSON_NOTHING, _JSON_NOTHING], 2, 0, 2, ("research_retry_reviews",)),
        ([_JSON_NOT_FIRED, _JSON_FOUND], 2, 2, 2, ("research_retry_search",)),
        ([_JSON_NOT_FIRED, _JSON_NOTHING, _JSON_FOUND], 3, 2, 3, ("research_retry_search", "research_retry_reviews")),
        # A retry whose JSON cannot be read has no findings to count (None): it may hold some, so it is kept.
        ([_JSON_NOTHING, GroundedAnswer(_TRUNCATED, ("q review",), ("u",))], 2, None, 2, ("research_retry_reviews",)),
    ],
)
def test_json_answers_drive_the_same_retries_and_record_them(answers, calls, findings, attempts, retries):
    llm = _ScriptedLLM(answers)
    note = EvidenceStyleScout(api_key="fake-key", llm=llm).research_work_style("A Book", ["An Author"])
    assert len(llm.research_prompts) == calls
    assert note.style_findings == findings
    assert note.attempts == attempts
    assert note.retry_prompts == retries
    first = llm.research_prompts[0]
    assert first == research.build_work_research_prompt("A Book", ["An Author"])
    for prompt in llm.research_prompts[1:]:
        # The retry instructions are prepended to the research prompt, unchanged.
        assert prompt.startswith("IMPORTANT: ") and prompt.endswith(first)
        instructions = prompt[: -len(first)]
        assert instructions in {
            research.FIRMER_INSTRUCTION,
            research.REVIEWS_INSTRUCTION,
            research.FIRMER_INSTRUCTION + research.REVIEWS_INSTRUCTION,
        }


# --- the preserved JSON prompts (inactive; GH #193) ---


def _json_prompts() -> dict[Entity, str]:
    return {
        Entity.WORK: research.build_work_research_prompt("A Book", ["An Author"], "A Series", as_json=True),
        Entity.AUTHOR: research.build_author_research_prompt("An Author", as_json=True),
        Entity.NARRATOR: research.build_narrator_research_prompt("A Narrator", as_json=True),
        Entity.EDITION: research.build_edition_research_prompt("A Book", ["An Author"], ["A Narrator"], as_json=True),
    }


_KEYS = {
    Entity.WORK: ("year", "series", "series_position"),
    Entity.AUTHOR: ("known_works",),
    Entity.NARRATOR: ("known_recordings",),
    Entity.EDITION: ("year", "narrators"),
}
_KEY_LINE = re.compile(r'^- "([a-z_]+)":', re.MULTILINE)


@pytest.mark.parametrize("entity", list(Entity))
def test_the_scout_sends_the_line_prompts_and_the_json_prompts_stay_separate(entity):
    line_name, json_name = research.RESEARCH_PROMPTS[entity], research.RESEARCH_JSON_PROMPTS[entity]
    assert json_name == f"{line_name}_json"
    assert "JSON" not in prompt_store.load(line_name).body
    assert "Answer with one JSON object and nothing else" in prompt_store.load(json_name).body


@pytest.mark.parametrize("entity", list(Entity))
def test_the_json_prompts_keep_the_search_plan_and_ask_for_no_urls(entity):
    prompt = _json_prompts()[entity]
    assert prompt.startswith("Search the web and report what")
    assert "Run at least two separate web searches" in prompt
    assert "Do not fill gaps from memory" in prompt
    assert _KEY_LINE.findall(prompt) == [*_KEYS[entity], "style_points", "verified", "source_count"]
    assert '{"point": the point as listed, "status": "found" or "not_found", "finding":' in prompt
    # Asking for addresses caused the only parse failure (unquoted URLs); sources come from
    # the provider's grounding record.
    assert '"sources"' not in prompt and "web address" not in prompt and "http" not in prompt
    assert "choose one" not in prompt
    assert "VERIFIED:" not in prompt and "SOURCES:" not in prompt


def _points(body: str) -> list[str]:
    """The style points a research prompt lists: its bullet lines that are not JSON keys."""
    bullets = [line[2:] for line in body.splitlines() if line.startswith("- ") and not line.startswith('- "')]
    if bullets:
        return [b.casefold() for b in bullets]
    inline = re.search(r"their usual: (.*?)\.\n", body)
    return [part.strip().casefold() for part in inline.group(1).split(";")] if inline else []


@pytest.mark.parametrize("entity", list(Entity))
def test_the_json_prompts_ask_about_the_same_style_points_as_the_line_prompts(entity):
    """Changing a line prompt's points without its JSON twin (or the reverse) fails here."""
    line_points = _points(prompt_store.load(research.RESEARCH_PROMPTS[entity]).body)
    assert line_points
    assert _points(prompt_store.load(research.RESEARCH_JSON_PROMPTS[entity]).body) == line_points


_SAMPLE_VALUES = {
    "year": 2011,
    "series": "none",
    "series_position": None,
    "known_works": [{"title": "Book One", "year": 2001}, {"title": "Book Two", "year": 2004}],
    "known_recordings": ["Book One", "Book Two"],
    "narrators": ["A Narrator"],
    "verified": True,
    "source_count": 4,
}


@pytest.mark.parametrize("entity", list(Entity))
def test_an_answer_in_the_shape_a_json_prompt_asks_for_parses_into_every_field(entity):
    """Every key the prompt asks for is a ResearchAnswer field, every key of a style point a
    StylePoint field, and an answer built from exactly those keys parses with nothing lost."""
    prompt = _json_prompts()[entity]
    keys = _KEY_LINE.findall(prompt)
    assert set(keys) <= set(research.ResearchAnswer.model_fields)
    point_keys = re.findall(r'"(\w+)": ', re.search(r"\{\"point\".*?\}", prompt).group(0))
    assert point_keys == ["point", "status", "finding"]
    assert set(point_keys) <= set(research.StylePoint.model_fields)
    points = _points(prompt)
    answer = {key: _SAMPLE_VALUES[key] for key in keys if key != "style_points"}
    answer["style_points"] = [
        {"point": point, "status": "found" if i % 2 == 0 else "not_found", "finding": "Said so." if i % 2 == 0 else ""}
        for i, point in enumerate(points)
    ]
    note = _note(f"```json\n{json.dumps(answer, indent=2)}\n```")
    assert note.answer is not None
    assert note.answer.model_fields_set == set(keys)
    assert [p.point.casefold() for p in note.answer.style_points] == points
    assert note.style_findings == (len(points) + 1) // 2
    assert (note.verified, note.stated_sources, note.enough_evidence) == (True, 4, True)
    expected_titles = {
        Entity.AUTHOR: (("Book One", 2001), ("Book Two", 2004)),
        Entity.NARRATOR: (("Book One", None), ("Book Two", None)),
    }.get(entity, ())
    assert note.facts.titles == expected_titles
    assert note.facts.narrators == (("A Narrator",) if entity is Entity.EDITION else ())
    assert note.facts.year == (2011 if entity in (Entity.WORK, Entity.EDITION) else None)
    assert note.facts.series_stated is (entity is Entity.WORK)


def test_the_identity_keys_the_parser_reads_are_the_ones_the_prompts_ask_for():
    asked = {key for keys in _KEYS.values() for key in keys}
    assert asked == set(research.IDENTITY_KEYS)
