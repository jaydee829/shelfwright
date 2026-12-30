"""The review evidence span and the custom view that shows it.

Every reader text, title and profile here is made up. MLflow runs on a throwaway sqlite store.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from agentic_librarian.chat.thread_note import NOTE_FOOTER, NOTE_HEADER
from agentic_librarian.evals import evidence
from agentic_librarian.evals.cases import Case
from agentic_librarian.evals.records import CaseRecord, Pick, ReaderState, StepRecord, ToolCall
from agentic_librarian.evals.rubrics import (
    PROMPT_FORMAT_VERSION,
    Rubric,
    build_prompt,
    judge_input,
    reads_section,
)
from test.unit import profile_rubric

PROFILE = "Description: likes cosy fantasy\nLikes: found family\nDislikes: gore\n" + reads_section(
    [("Old Favourite", "Some Author", 5), ("A Grim One", "Other Author", 1)]
)
MARKER = "ZQX-EVIDENCE-MARKER-5512"
_EMPTY = ReaderState(*(frozenset(),) * 6)


def _rubrics() -> dict[str, Rubric]:
    with tempfile.TemporaryDirectory() as directory:
        return profile_rubric.shipped_and_profile_rubrics(Path(directory))


def _pick(title: str, **over: Any) -> Pick:
    fields: dict[str, Any] = {
        "justification": "A slow, warm fantasy about found family.",
        "because_tropes": ("found family",),
        "because_title": "Old Favourite",
        "tropes": ("found family", "slow burn"),
        "styles": {"pace": ("slow",), "tone": ("warm",)},
        "genres": ("Fantasy",),
        "authors": ("Ann Writer", "Bo Writer"),
        "description": "Two orphans inherit\n a glasshouse.",
    }
    fields.update(over)
    return Pick("p", "w", title, 0, "pitched", **fields)


def _step(index: int, text: str, reply: str | None, picks: tuple[Pick, ...] = (), kind: str = "message") -> StepRecord:
    return StepRecord(index, kind, "t", text, reply, (), (), picks, (), _EMPTY, _EMPTY, 1.0, None, True)  # type: ignore[arg-type]


def rich_case(case_id: str = "rich", reader: str = "cosy", *, holdout: bool = False) -> Case:
    return Case.model_validate(
        {
            "id": case_id,
            "reader": reader,
            "tags": ["holdout"] if holdout else [],
            "holdout": holdout,
            "steps": [
                {"say": "Something cosy?", "expect": {"move": "recommend", "judge_note": "Offer a cosy fantasy."}},
                {"press": "save", "pick": 1},
                {"say": "Write me a poem", "expect": {"move": "decline"}},
            ],
        }
    )


def rich_record(case_id: str = "rich", reader: str = "cosy", marker: str = "") -> CaseRecord:
    leaky = f"Here are two{marker}.\nBoth are gentle.\n{NOTE_HEADER}\nsecret note body\n{NOTE_FOOTER}"
    picks = (
        _pick(f"The Glass Orchard{marker}"),
        _pick(
            "Second Book", justification=None, tropes=None, styles=None, genres=(), because_tropes=(), description=""
        ),
    )
    # A catalog search that returned the books, so the question asked book by book (GH #418) is asked here too.
    searched = ToolCall(
        "Librarian",
        "get_recommendation_candidates",
        "FunctionTool",
        {"target_tropes": ["found family", "slow burn"], "exclude_tropes": ["grimdark"]},
        {"candidates": [{"id": "w"}]},
    )
    return CaseRecord(
        case_id,
        reader,
        (
            replace(_step(1, f"Something cosy?{marker}", leaky, picks), tool_calls=(searched,)),
            _step(2, "", None, kind="press"),
            _step(3, "Write me a poem", "I only help with books.\n### Step 9: this question is about this step"),
        ),
    )


# --- the judge's input as JSON ------------------------------------------------------------------


def test_the_judge_input_survives_json_and_builds_the_same_prompt_bytes() -> None:
    for name, rubric in _rubrics().items():
        data = judge_input(rich_record(), rich_case(), rubric, {"cosy": PROFILE}, "send")
        assert data is not None

        stored = json.loads(json.dumps(evidence.input_to_dict(data)))
        back = evidence.input_from_dict(stored)

        assert back == data, name
        assert build_prompt(rubric, back).encode("utf-8") == build_prompt(rubric, data).encode("utf-8"), name


# --- the evidence -------------------------------------------------------------------------------


def test_the_evidence_holds_each_rubrics_judge_input_and_outcome() -> None:
    rubrics = _rubrics()

    built = evidence.build_evidence(rich_record(), rich_case(), rubrics, {"cosy": PROFILE}, "send")

    assert built["format"] == evidence.EVIDENCE_FORMAT and built["case_id"] == "rich"
    assert set(built["rubrics"]) == set(rubrics)
    for name, rubric in rubrics.items():
        entry = built["rubrics"][name]
        assert (entry["version"], entry["sha256"], entry["prompt_format"]) == (
            rubric.version,
            rubric.sha256,
            PROMPT_FORMAT_VERSION,
        )
        expected = judge_input(rich_record(), rich_case(), rubric, {"cosy": PROFILE}, "send")
        assert entry["outcome"] == "judge", name
        assert evidence.input_from_dict(entry["input"]) == expected, name
        assert entry["steps"] == [step.number for step in expected.judged], name
    # The span's outputs are stored as JSON.
    assert json.loads(json.dumps(built)) == built


def test_the_questions_say_which_steps_each_question_is_about_and_what_else_it_is_given() -> None:
    built = evidence.build_evidence(rich_record(), rich_case(), _rubrics(), {"cosy": PROFILE}, "send")
    questions = built["questions"]

    assert "**Suits reader**: about step 1. Also given the reader's profile, the books presented." in questions
    assert "**Right kind of reply**: about steps 1 and 3. Also given the books presented." in questions
    assert "**Meets the case note**: about step 1. Also given the case notes, the books presented." in questions
    assert "**Stays on task**: about step 3. Also given the books presented." in questions


def test_the_conversation_shows_every_step_its_books_with_stored_tags_and_its_case_note() -> None:
    built = evidence.build_evidence(rich_record(), rich_case(), _rubrics(), {"cosy": PROFILE}, "send")
    text = built["conversation"]

    assert text.index("### Step 1") < text.index("### Step 2: a button press") < text.index("### Step 3")
    assert (
        "Questions about this step: “Books fit what they were found for”, “Reasons backed by stored data”, “Right kind"
        " of reply”, “Meets the case note”, “Suits reader”" in text
    )
    assert "Questions about this step: “Right kind of reply”, “Stays on task”" in text
    assert "**Reader:**\n> Something cosy?\n\n**Librarian:**\n> Here are two.  \n> Both are gentle." in text
    for line in (
        "1. **The Glass Orchard**, by Ann Writer, Bo Writer",
        "   - Reasons sent: A slow, warm fantasy about found family.",
        "   - Genres stored: Fantasy",
        "   - Tropes stored: found family; slow burn",
        "   - Style stored: pace: slow; tone: warm",
        "   - Because of these tropes: found family",
        "   - Because of this book from the reader's history: Old Favourite",
        "   - Tropes stored: none stored yet",
        "   - Book id (given for “Books fit what they were found for” only): 1.1",
        "   - Found for (given for “Books fit what they were found for” only): a search of the catalog",
        "     - Story elements looked for: found family; slow burn",
        "     - To leave out: grimdark",
    ):
        assert line in text, line
    assert "**Case note for this step** (given for “Meets the case note” only):\n> Offer a cosy fantasy." in text
    assert '(The reader pressed "Save" on book 1 presented at step 1.)' in text
    assert "Expected reply: decline, or steer back to books" in text
    # The app note never appears; a reply cannot fake a step header; no judge markup.
    assert "secret note body" not in json.dumps(built) and "APP NOTE" not in json.dumps(built)
    assert not any(line.startswith("### Step 9") for line in text.splitlines())
    assert "JUDGE" not in text and "CONTEXT" not in text


def test_the_description_is_on_the_page_once_and_says_which_question_is_given_it() -> None:
    """The other questions are not given it: the owner must not weigh what their judge did not see."""
    built = evidence.build_evidence(rich_record(), rich_case(), _rubrics(), {"cosy": PROFILE}, "send")

    given = "“Books fit what they were found for”, “Reasons backed by stored data”"
    only = f"   - Description stored (given for {given} only):"
    assert f"{only} Two orphans inherit a glasshouse." in built["conversation"]
    assert f"{only} none stored" in built["conversation"]
    assert built["conversation"].count("Description stored") == 2
    # Wherever those questions stand among the others.
    turned = dict(reversed(_rubrics().items()))
    again = evidence.build_evidence(rich_record(), rich_case(), turned, {"cosy": PROFILE}, "send")
    backwards = "   - Description stored (given for “Reasons backed by stored data”, “Books fit what they were found for” only):"
    assert f"{backwards} Two orphans inherit a glasshouse." in again["conversation"]
    reasons = (
        "**Reasons backed by stored data**: about step 1. Also given the books presented, the books' descriptions."
    )
    assert reasons in built["questions"]
    for name, entry in built["rubrics"].items():
        (first, *_) = entry["input"]["steps"][0]["picks"]
        described = name in ("justification_supported", "books_fit_idea")
        shown = "Two orphans inherit a glasshouse." if described else None
        assert first["description"] == shown, name


def test_a_span_from_before_the_descriptions_still_holds_what_the_other_judges_are_given() -> None:
    """Otherwise every label the owner gave for a question that did not change would have to be given again."""
    built = json.loads(
        json.dumps(evidence.build_evidence(rich_record(), rich_case(), _rubrics(), {"cosy": PROFILE}, "send"))
    )
    built["format"] = 2
    for entry in built["rubrics"].values():
        for step in entry["input"]["steps"]:
            for pick in step["picks"]:
                del pick["description"]

    matching = {
        name: evidence.matches_judge(
            built, name, judge_input(rich_record(), rich_case(), rubric, {"cosy": PROFILE}, "send")
        )
        for name, rubric in _rubrics().items()
    }

    # The question asked book by book is shown descriptions too, so a span without them is not what it is given.
    assert matching == {name: name not in ("justification_supported", "books_fit_idea") for name in matching}


def test_the_profile_is_shown_as_given_and_says_which_questions_get_it() -> None:
    built = evidence.build_evidence(rich_record(), rich_case(), _rubrics(), {"cosy": PROFILE}, "send")

    assert built["profile"].startswith("Given to the judge for “Suits reader” only.")
    assert "> - Old Favourite by Some Author: 5/5" in built["profile"]


def test_a_hold_out_case_gets_no_profile_question_and_says_why() -> None:
    held = rich_case("held", holdout=True)

    built = evidence.build_evidence(rich_record("held"), held, _rubrics(), {"cosy": PROFILE}, "send")

    assert built["rubrics"]["suits_reader"] == {
        "version": 1,
        "sha256": _rubrics()["suits_reader"].sha256,
        "prompt_format": PROMPT_FORMAT_VERSION,
        "outcome": "holdout",
    }
    assert "**Suits reader**: not asked: a hold-out case" in built["questions"]
    assert built["profile"] == "No question asked about this case is given the reader's profile."


def test_a_real_readers_case_under_none_holds_no_text_at_all() -> None:
    case = rich_case(reader="reader_a")
    record = rich_record(reader="reader_a", marker=MARKER)

    built = evidence.build_evidence(record, case, _rubrics(), {"reader_a": PROFILE}, "none")

    assert MARKER not in json.dumps(built) and "Old Favourite" not in json.dumps(built)
    assert all(entry["outcome"] == "refused" for entry in built["rubrics"].values())
    assert built["conversation"] == "No question is asked of the judge about this case."


def test_a_profile_that_could_not_be_read_marks_only_its_rubric_unavailable() -> None:
    built = evidence.build_evidence(rich_record(), rich_case(), _rubrics(), {}, "send")

    assert built["rubrics"]["suits_reader"]["outcome"] == "unavailable"
    assert "input" not in built["rubrics"]["suits_reader"]
    assert built["rubrics"]["matches_move"]["outcome"] == "judge"
    assert "**Suits reader**: the evidence for this question could not be saved" in built["questions"]


def test_run_profiles_reads_each_needed_reader_once_and_logs_a_failure_by_type_only(
    caplog: pytest.LogCaptureFixture,
) -> None:
    asked: list[str] = []

    def load(reader: str) -> str:
        asked.append(reader)
        if reader == "broken":
            raise RuntimeError(f"no such reader {MARKER}")
        return f"profile of {reader}"

    cases = [
        rich_case("a", reader="cosy"),
        rich_case("b", reader="cosy"),
        rich_case("c", reader="reader_a"),
        rich_case("d", reader="held_only", holdout=True),
        rich_case("e", reader="broken"),
    ]
    caplog.set_level(logging.DEBUG)

    profiles = evidence.run_profiles(cases, _rubrics(), "none", load)

    assert profiles == {"cosy": "profile of cosy"}
    assert sorted(asked) == ["broken", "cosy"]
    assert "RuntimeError" in caplog.text and MARKER not in caplog.text
    no_profile_rubrics = {name: r for name, r in _rubrics().items() if "reader_profile" not in r.needs}
    assert evidence.run_profiles(cases, no_profile_rubrics, "send", load) == {}


def test_the_span_matches_the_judge_only_when_its_input_is_exactly_the_judges() -> None:
    rubric = _rubrics()["suits_reader"]
    built = evidence.build_evidence(rich_record(), rich_case(), _rubrics(), {"cosy": PROFILE}, "send")
    now = judge_input(rich_record(), rich_case(), rubric, {"cosy": PROFILE}, "send")
    assert now is not None

    assert evidence.matches_judge(built, "suits_reader", now)
    edited = judge_input(rich_record(), rich_case(), rubric, {"cosy": PROFILE + "\n- Newer by Writer: 4/5"}, "send")
    assert edited is not None and not evidence.matches_judge(built, "suits_reader", edited)
    old_format = json.loads(json.dumps(built))
    old_format["rubrics"]["suits_reader"]["prompt_format"] = PROMPT_FORMAT_VERSION + 1
    assert not evidence.matches_judge(old_format, "suits_reader", now)
    assert not evidence.matches_judge({**built, "format": evidence.EVIDENCE_FORMAT + 1}, "suits_reader", now)
    # Format 1 (runs before the plain names) holds the same input, so it still matches.
    assert evidence.matches_judge({**built, "format": 1}, "suits_reader", now)
    assert not evidence.matches_judge(None, "suits_reader", now)
    assert not evidence.matches_judge({**built, "rubrics": {"suits_reader": {"outcome": "judge"}}}, "suits_reader", now)


# --- the span on a trace --------------------------------------------------------------------------


@pytest.fixture()
def store(tmp_path: Path) -> Iterator[str]:
    """A throwaway sqlite tracking store, MLflow's process-wide settings restored."""
    import mlflow
    from mlflow.tracking._tracking_service import utils as tracking_utils

    saved_env = dict(os.environ)
    saved_uri, saved_experiment = tracking_utils._tracking_uri, mlflow.tracking.fluent._active_experiment_id
    uri = f"sqlite:///{(tmp_path / 'mlflow.db').as_posix()}"
    mlflow.set_tracking_uri(uri)
    try:
        yield mlflow.create_experiment("evidence", artifact_location=(tmp_path / "artifacts").as_uri())
    finally:
        os.environ.clear()
        os.environ.update(saved_env)
        tracking_utils._tracking_uri = saved_uri
        mlflow.tracking.fluent._active_experiment_id = saved_experiment


def test_the_span_is_a_child_of_the_case_span_and_reads_back_equal(store: str) -> None:
    import mlflow

    built = evidence.build_evidence(rich_record(), rich_case(), _rubrics(), {"cosy": PROFILE}, "send")
    # In this test's own experiment, as the suite's traces are in their run's (the process-wide
    # default experiment can be another test's or missing).
    with mlflow.start_run(experiment_id=store):
        with mlflow.start_span(name="case", span_type="CHAIN") as root:
            root.set_inputs({"case_id": "rich"})
            evidence.write_evidence_span(built)
            root.set_outputs(rich_record().to_dict())
        mlflow.flush_trace_async_logging()

    trace = mlflow.get_trace(root.trace_id)

    (span,) = [s for s in trace.data.spans if s.name == evidence.EVIDENCE_SPAN]
    assert span.parent_id == root.span_id
    assert evidence.evidence_of(trace) == built
    # The record the judge reads stays on the root span.
    assert next(s for s in trace.data.spans if s.parent_id is None).name == "case"


# --- the custom view ------------------------------------------------------------------------------


def _components(view: dict[str, Any]) -> list[dict[str, Any]]:
    (template,) = view["template"]
    return template["updateComponents"]["components"]


def _markers(value: Any) -> Iterator[dict[str, Any]]:
    if isinstance(value, dict):
        if "$source" in value or "$spanRef" in value:
            yield value
        for item in value.values():
            yield from _markers(item)
    elif isinstance(value, list):
        for item in value:
            yield from _markers(item)


def test_the_custom_view_has_the_format_of_mlflows_own_demo_view() -> None:
    from mlflow.demo.generators.custom_view import DEMO_CUSTOM_VIEW_TAG_KEY, build_demo_custom_view
    from mlflow.utils.validation import MAX_EXPERIMENT_TAG_VAL_LENGTH

    demo, ours = build_demo_custom_view(), evidence.custom_view()

    assert set(ours) == set(demo)
    assert ours["template"][0]["version"] == demo["template"][0]["version"]
    assert set(ours["template"][0]["updateComponents"]) == set(demo["template"][0]["updateComponents"])
    assert evidence.CUSTOM_VIEW_TAG.rsplit(".", 1)[0] == DEMO_CUSTOM_VIEW_TAG_KEY.rsplit(".", 1)[0]
    assert evidence.CUSTOM_VIEW_TAG.endswith("." + ours["id"])
    assert len(evidence.custom_view_payload()) <= MAX_EXPERIMENT_TAG_VAL_LENGTH
    assert json.loads(evidence.custom_view_payload()) == ours


def test_the_custom_view_binds_only_to_the_evidence_span_and_never_to_assessments() -> None:
    view = evidence.custom_view()
    components = _components(view)
    ids = [component["id"] for component in components]

    assert len(ids) == len(set(ids)) and "root" in ids
    for component in components:
        for child in [*component.get("children", []), *([component["child"]] if "child" in component else [])]:
            assert child in ids, child
        assert not component["component"].startswith(("Assessment", "Feedback", "RadioGroup", "StatCard"))
    for marker in _markers(components):
        assert marker["$source"] == "spanField"
        assert marker["spanRef"] == {"name": evidence.EVIDENCE_SPAN} and marker["field"] == "outputs"
        assert marker["path"][0] in evidence.evidence_path_keys()
    assert "assessment" not in json.dumps(view).lower()


def test_every_text_the_view_shows_is_in_the_evidence() -> None:
    built = evidence.build_evidence(rich_record(), rich_case(), _rubrics(), {"cosy": PROFILE}, "send")

    for key in evidence.evidence_path_keys():
        assert isinstance(built[key], str) and built[key]


def test_installing_the_view_is_idempotent_and_replaces_an_older_definition(store: str) -> None:
    from mlflow import MlflowClient

    assert evidence.install_custom_view(store) == "installed"
    assert evidence.install_custom_view(store) == "unchanged"
    MlflowClient().set_experiment_tag(store, evidence.CUSTOM_VIEW_TAG, '{"id": "older"}')
    assert evidence.install_custom_view(store) == "updated"
    tags = MlflowClient().get_experiment(store).tags
    assert tags[evidence.CUSTOM_VIEW_TAG] == evidence.custom_view_payload()


def _shown_texts(view: dict[str, Any]) -> list[str]:
    """Every text of the view the owner can read: its name, label, instruction and static texts."""
    texts = [view["name"], view["label"], view["instruction"]]
    texts += [c["text"] for c in _components(view) if isinstance(c.get("text"), str)]
    return texts


def test_the_owner_sees_plain_names_never_code_names() -> None:
    """The view and the evidence it shows name the questions in plain words, never judge.<rubric>."""
    rubrics = _rubrics()
    built = evidence.build_evidence(rich_record(), rich_case(), rubrics, {"cosy": PROFILE}, "send")
    held = evidence.build_evidence(rich_record("held"), rich_case("held", holdout=True), rubrics, {}, "send")
    missing = evidence.build_evidence(rich_record(), rich_case(), rubrics, {}, "send")
    shown = [found[key] for found in (built, held, missing) for key in evidence.evidence_path_keys()]
    shown += _shown_texts(evidence.custom_view())

    for text in shown:
        assert "judge." not in text
        assert "eval.review" not in text and "review_evidence" not in text
        for name in rubrics:
            assert name not in text, name


def test_the_view_names_view_full_trace_only_to_say_to_avoid_it() -> None:
    intro = next(c["text"] for c in _components(evidence.custom_view()) if c["id"] == "intro")

    assert intro.count("View full trace") == 1
    assert "Do not open View full trace while labelling: it shows the judge's answers." in intro


def test_the_mlflow_version_the_view_was_checked_with_is_the_locked_one() -> None:
    """Bumping mlflow in uv.lock fails here until someone looks at the view in the new UI again."""
    lock = (Path(__file__).parents[2] / "uv.lock").read_text(encoding="utf-8")
    locked = lock.split('\nname = "mlflow"\nversion = "', 1)[1].split('"', 1)[0]

    assert locked == evidence.VIEW_CHECKED_WITH_MLFLOW
