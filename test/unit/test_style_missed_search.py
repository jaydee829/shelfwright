"""Missed-search diagnostics: when a research attempt's search did not fire, say what came back.

In the 50-record pilot 5 of 12 editions needed a second research call because the first had
no search record. A missing record is not proof that no search ran: on 2.5 Flash a JSON
answer cites real pages through grounding redirect links and still comes back with no
grounding_metadata (ADR-080). Each missed attempt therefore records whether the record was
absent or present but empty, and the answer's shape, never its text.
"""

from __future__ import annotations

import json
import logging

import pytest

from agentic_librarian.scouts import grounded_llm as gl
from agentic_librarian.scouts.grounded_llm import GroundedAnswer
from agentic_librarian.style_vocab import research
from agentic_librarian.style_vocab.research import MissedSearch, describe_missed_search
from agentic_librarian.style_vocab.scout import EvidenceStyleScout

REDIRECT = "https://vertexaisearch.cloud.google.com/grounding-api-redirect/AbC-123_xyz"
LINES = "- Tense: past\n- Pace: brisk\nYEAR: 2011\nSERIES: none\nVERIFIED: true\nSOURCES: 3"
JSON_BODY = json.dumps({"verified": True, "style_points": [{"point": "Tense", "status": "found", "finding": "Past."}]})


@pytest.mark.parametrize(
    ("text", "answer_format", "redirects", "others"),
    [
        (f"```json\n{JSON_BODY}\n```", research.FENCED_JSON, 0, 0),
        (f"Here it is:\n```\n{JSON_BODY}\n```", research.FENCED_JSON, 0, 0),
        (JSON_BODY, research.BARE_JSON, 0, 0),
        (f"Sure. {JSON_BODY} Done.", research.BARE_JSON, 0, 0),
        (LINES, research.LINES, 0, 0),
        ("* **Tone:** dark\n1. Pace: brisk", research.LINES, 0, 0),
        ("A brisk, dark thriller, by all accounts.", research.PROSE, 0, 0),
        # Cut-off or malformed JSON: neither JSON nor lines.
        ('```json\n{"verified": true, "style_points": [', research.UNREADABLE_JSON, 0, 0),
        ('{"verified": true,}', research.UNREADABLE_JSON, 0, 0),
        ("", research.EMPTY, 0, 0),
        ("   \n", research.EMPTY, 0, 0),
        (
            f'```json\n{{"verified": true, "style_points": [], "x": ["{REDIRECT}", "{REDIRECT}2"]}}\n```',
            research.FENCED_JSON,
            2,
            0,
        ),
        (f"{LINES}\nSee {REDIRECT} and https://www.example.org/review (and http://a.example/b).", research.LINES, 1, 2),
    ],
    ids=[
        "fenced_json",
        "bare_fence",
        "bare_json",
        "json_in_prose",
        "lines",
        "markdown_lines",
        "prose",
        "truncated_json",
        "trailing_comma",
        "empty",
        "blank",
        "json_with_redirects",
        "lines_with_links",
    ],
)
def test_a_missed_search_records_the_answer_shape_and_links_but_no_text(text, answer_format, redirects, others):
    missed = describe_missed_search(2, text, gl.RECORD_ABSENT)
    assert missed == MissedSearch(
        attempt=2,
        grounding_record=gl.RECORD_ABSENT,
        answer_format=answer_format,
        redirect_links=redirects,
        other_urls=others,
        answer_chars=len(text),
    )
    assert set(missed.to_dict()) == {
        "attempt",
        "grounding_record",
        "answer_format",
        "redirect_links",
        "other_urls",
        "answer_chars",
    }


class _SequenceLLM:
    def __init__(self, answers):
        self._answers = list(answers)
        self.prompts: list[str] = []

    def generate_with_grounding(self, prompt):
        self.prompts.append(prompt)
        return self._answers[min(len(self.prompts), len(self._answers)) - 1]

    def generate(self, prompt, grounded=True):
        raise AssertionError("research only")


_FIRED = GroundedAnswer(LINES, ("a review query",), ("https://a",), gl.RECORD_PRESENT)
_ABSENT = GroundedAnswer(f"```json\n{JSON_BODY}\n```\n{REDIRECT}", (), (), gl.RECORD_ABSENT)
_EMPTY = GroundedAnswer("A brisk thriller.", (), (), gl.RECORD_EMPTY)
_NOTHING = GroundedAnswer(
    "- Tense: not found\n- Pace: not found\nYEAR: 2011\nSERIES: none\nVERIFIED: true\nSOURCES: 2",
    ("q",),
    ("https://a",),
    gl.RECORD_PRESENT,
)


def _missed(attempt: int, answer: GroundedAnswer) -> MissedSearch:
    return describe_missed_search(attempt, answer.text, answer.grounding_record)


@pytest.mark.parametrize(
    ("answers", "expected"),
    [
        # A first attempt that searched records nothing.
        ([_FIRED], ()),
        ([_NOTHING, _FIRED], ()),
        ([_ABSENT, _FIRED], ((1, _ABSENT),)),
        ([_EMPTY, _ABSENT, _FIRED], ((1, _EMPTY), (2, _ABSENT))),
        # All three missed: all three recorded, and the note says the search did not fire.
        ([_ABSENT, _EMPTY, _ABSENT], ((1, _ABSENT), (2, _EMPTY), (3, _ABSENT))),
        # A miss on the reviews retry, after a verified note with no findings.
        ([_NOTHING, _ABSENT], ((2, _ABSENT), (3, _ABSENT))),
    ],
)
def test_each_research_attempt_whose_search_did_not_fire_is_recorded_on_the_note(answers, expected, caplog):
    llm = _SequenceLLM(answers)
    with caplog.at_level(logging.WARNING, logger="agentic_librarian.style_vocab.scout"):
        note = EvidenceStyleScout(api_key="fake-key", llm=llm).research_edition_style(
            "A Book", ["An Author"], ["A Narrator"]
        )
    assert note.missed_attempts == tuple(_missed(attempt, answer) for attempt, answer in expected)
    logged = [r for r in caplog.records if r.getMessage().startswith("style research missed search ")]
    assert len(logged) == len(expected)
    for record, (attempt, answer) in zip(logged, expected, strict=True):
        payload = json.loads(record.getMessage().removeprefix("style research missed search "))
        assert payload == {
            "subject": 'edition "A Book" by An Author, narrated by A Narrator',
            "entity": "edition",
            **_missed(attempt, answer).to_dict(),
        }
        # Catalog data only: never the answer itself.
        assert answer.text.strip() not in record.getMessage()
        assert record.levelno == logging.WARNING


def test_a_deadline_before_a_retry_keeps_the_misses_already_recorded():
    from agentic_librarian.style_vocab.pipeline import TimeBudgetExceededError

    calls = {"n": 0}

    def deadline_after_two():
        calls["n"] += 1
        if calls["n"] >= 2:
            raise TimeBudgetExceededError("spent")

    llm = _SequenceLLM([_NOTHING, _ABSENT, _FIRED])
    note = EvidenceStyleScout(api_key="fake-key", llm=llm).research_work_style(
        "A Book", ["An Author"], before_retry=deadline_after_two
    )
    # The verified first note is kept; the miss on the second attempt is still reported.
    assert len(llm.prompts) == 2
    assert note.style_findings == 0 and note.enough_evidence
    assert note.missed_attempts == (_missed(2, _ABSENT),)


def test_a_line_format_answer_with_no_record_is_told_apart_from_an_empty_record():
    llm = _SequenceLLM([GroundedAnswer(LINES, (), (), gl.RECORD_EMPTY), _FIRED])
    note = EvidenceStyleScout(api_key="fake-key", llm=llm).research_author_style("An Author")
    (missed,) = note.missed_attempts
    assert (missed.grounding_record, missed.answer_format, missed.redirect_links) == (
        gl.RECORD_EMPTY,
        research.LINES,
        0,
    )
