"""The review evidence: what the judge will be given about a case, written onto its trace when the case runs.

The owner labels the judge's verdicts in MLflow's review pane, blind (never seeing a verdict),
on exactly the evidence the judge had. The pane cannot show a trace tag, and no supported API
adds a span to a finished trace, so the evidence is written while the case runs: a child span
``review_evidence`` of the ``case`` span. Its outputs hold, per rubric, the judge's input
(``rubrics.JudgeInput`` as plain JSON, from ``rubrics.prepare_judge_call``: the judge pass's
own rule and builder), and three Markdown texts that one experiment custom view
(``custom_view``) shows: the questions asked about the case, the reader's profile, and the
conversation with every presented book's stored genres, tropes, style tags and description and the
case notes. The view binds only to that span: no assessment, so no verdict, is ever on it.

Run time and judge time read the same things except where named here. The case and the record
are the ones the judge reads back from the trace (the ``case`` expectation and the root span's
outputs); a book's genres, tropes and style tags are those the record captured when the step ran,
for both. The rubric files, the persona files, the ``real_readers`` setting and the real readers'
profiles (from the run's eval template) are read when the case runs here, and again when the
judge pass runs. ``labels`` therefore refuses, as the judge pass does, when the persona files
differ from the run's, compares each queued trace's span with the judge's input rebuilt at
labelling time, and where they differ writes the ``eval.review.<rubric>`` tag and queues the
pair apart (``labels.TAG_QUEUE_SUFFIX``), never beside the pairs the custom view serves.

The texts the owner reads name each question by its plain name (``labels.OWNER_NAMES``), never
by its code name; the judge's prompt is built from ``input`` alone and is not touched by them.

Privacy: the span holds conversation text, titles and a reader's rated reads, like the root
span's outputs beside it, and stays in the local MLflow store. Nothing here prints or logs text
from it. Under ``real_readers = "none"`` a real reader's case gets no input and no text.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

from agentic_librarian.evals.cases import Case
from agentic_librarian.evals.constants import REAL_READERS
from agentic_librarian.evals.errors import EvalInputError
from agentic_librarian.evals.labels import _EXPECTED_REPLY, _quote, _view_pick, owner_name
from agentic_librarian.evals.records import CaseRecord
from agentic_librarian.evals.rubrics import (
    PROMPT_FORMAT_VERSION,
    FoundFor,
    JudgeInput,
    JudgePick,
    JudgeStep,
    Rubric,
    prepare_judge_call,
)

logger = logging.getLogger(__name__)

EVIDENCE_SPAN = "review_evidence"
# Raised with any change to what the span holds or how its Markdown reads. 2: the Markdown
# names the questions in plain words (1 named them judge.<rubric>). 3: a book can carry its
# description. 4: a book can carry what it was found for, and its book id (GH #418).
EVIDENCE_FORMAT = 4
# The formats whose ``rubrics.<name>.input`` ``input_from_dict`` reads. In 1 and 2 no book has a
# description, and before 4 none what it was found for, which is also what a rubric that does not ask
# for them is given now.
_INPUT_FORMATS = frozenset({1, 2, 3, 4})
UNAVAILABLE = "unavailable"

CUSTOM_VIEW_ID = "shelfwright-judge-evidence"
CUSTOM_VIEW_NAME = "Judge evidence"
# The experiment tag MLflow's UI reads saved views from (``mlflow.utils.mlflow_tags``).
CUSTOM_VIEW_TAG = f"mlflow.customView.view.v1.{CUSTOM_VIEW_ID}"
# A fixed creation time keeps the stored definition byte-for-byte the same on every install.
CUSTOM_VIEW_CREATED_AT_MS = 1
# The A2UI template version MLflow 3.18.1's own demo view uses.
A2UI_VERSION = "v0.9"
# The MLflow whose UI was seen to draw this view (its Markdown component, ``renderIfSpan`` by
# name and ``spanField.path`` are undocumented). A test holds it to uv.lock's mlflow, and
# ``label`` warns when the installed MLflow differs: the view could then be silently empty.
VIEW_CHECKED_WITH_MLFLOW = "3.18.1"

_NOT_ASKED = {
    "refused": "not asked: real readers' cases are not sent to the judge",
    "holdout": "not asked: a hold-out case (the hold-out grader grades it)",
    "not_applicable": "not asked: no step of this case is one it is about",
    "empty_profile": "not asked: the reader's profile lists no rated read",
    "not_checkable": "not asked: every step it is about errored or never ran",
    UNAVAILABLE: "the evidence for this question could not be saved when the case ran, so it is not on this page",
}
_NEEDS = {
    "reader_profile": "the reader's profile",
    "picks": "the books presented",
    "description": "the books' descriptions",
    "note": "the case notes",
    "found_for": "what each book was found for",
}


# --- the judge's input as plain JSON ----------------------------------------------------------


def input_to_dict(data: JudgeInput) -> dict[str, Any]:
    """A judge input as JSON-safe values (tuples as lists); ``input_from_dict`` reads it back equal."""
    return json.loads(json.dumps(_plain(data)))


def _plain(value: Any) -> Any:
    if isinstance(value, JudgeInput | JudgeStep | JudgePick | FoundFor):
        return {name: _plain(getattr(value, name)) for name in value.__dataclass_fields__}
    if isinstance(value, tuple | list):
        return [_plain(item) for item in value]
    return value


def _strings(value: Any) -> tuple[str, ...]:
    return tuple(str(item) for item in value)


def _pick_from(raw: Mapping[str, Any]) -> JudgePick:
    return JudgePick(
        title=raw["title"],
        authors=_strings(raw["authors"]),
        genres=_strings(raw["genres"]),
        tropes=None if raw["tropes"] is None else _strings(raw["tropes"]),
        styles=None if raw["styles"] is None else tuple((str(field), _strings(tags)) for field, tags in raw["styles"]),
        reasons=raw["reasons"],
        because_tropes=_strings(raw["because_tropes"]),
        because_title=raw["because_title"],
        description=raw.get("description"),
        found_for=None if raw.get("found_for") is None else tuple(_found_from(entry) for entry in raw["found_for"]),
        book_id=raw.get("book_id"),
        not_asked=raw.get("not_asked"),
    )


def _found_from(raw: Mapping[str, Any]) -> FoundFor:
    return FoundFor(
        source=raw["source"],
        idea=None if raw["idea"] is None else int(raw["idea"]),
        reach=raw["reach"],
        kind=raw["kind"],
        what=raw["what"],
        tropes=_strings(raw["tropes"]),
        genres=_strings(raw["genres"]),
        styles=_strings(raw["styles"]),
        avoid=_strings(raw["avoid"]),
    )


def input_from_dict(raw: Mapping[str, Any]) -> JudgeInput:
    """The judge input ``input_to_dict`` wrote.

    Raises:
        KeyError, TypeError, ValueError: If ``raw`` is not such a dict.
    """
    return JudgeInput(
        case_id=raw["case_id"],
        reader=raw["reader"],
        steps=tuple(
            JudgeStep(
                number=int(step["number"]),
                kind=step["kind"],
                reader_text=step["reader_text"],
                reply=step["reply"],
                picks=tuple(_pick_from(pick) for pick in step["picks"]),
                expected_move=step["expected_move"],
                judge_note=step["judge_note"],
                judged=bool(step["judged"]),
            )
            for step in raw["steps"]
        ),
        reader_profile=raw["reader_profile"],
        left_out=_strings(raw["left_out"]),
    )


# --- building the evidence --------------------------------------------------------------------


def build_evidence(
    record: CaseRecord,
    case: Case,
    rubrics: Mapping[str, Rubric],
    profiles: Mapping[str, str],
    real_readers: str,
) -> dict[str, Any]:
    """The span's outputs for one case: per rubric, what the judge will be given, and its Markdown.

    Each rubric's entry has its ``version``, ``sha256``, the ``prompt_format``, the
    ``outcome`` of ``rubrics.prepare_judge_call`` (``"unavailable"`` when that raised, e.g. a
    profile that could not be read) and, when the judge is asked (``"judge"``), the judged
    ``steps`` and the ``input``.

    Args:
        record: What the case did, as the trace's root span stores it.
        case: The case, as its ``case`` expectation stores it.
        rubrics: The rubrics by name.
        profiles: Reader key to profile, as the judge pass reads them.
        real_readers: ``"send"`` or ``"none"``.

    Returns:
        ``format``, ``case_id``, ``questions``, ``profile``, ``conversation`` (Markdown) and
        ``rubrics``.
    """
    entries: dict[str, dict[str, Any]] = {}
    asked: dict[str, tuple[Rubric, JudgeInput]] = {}
    for name, rubric in rubrics.items():
        entry: dict[str, Any] = {
            "version": rubric.version,
            "sha256": rubric.sha256,
            "prompt_format": PROMPT_FORMAT_VERSION,
        }
        try:
            prepared = prepare_judge_call(record, case, rubric, profiles, real_readers)
        except EvalInputError:
            entry["outcome"] = UNAVAILABLE
        else:
            entry["outcome"] = prepared.outcome
            if prepared.data is not None:
                entry["steps"] = [step.number for step in prepared.data.judged]
                entry["input"] = input_to_dict(prepared.data)
                asked[name] = (rubric, prepared.data)
        entries[name] = entry
    return {
        "format": EVIDENCE_FORMAT,
        "case_id": case.id,
        "questions": questions_markdown(entries, asked),
        "profile": profile_markdown(asked),
        "conversation": conversation_markdown(asked),
        "rubrics": entries,
    }


def _numbers(numbers: Sequence[int]) -> str:
    words = [str(n) for n in numbers]
    if len(words) == 1:
        return f"step {words[0]}"
    return "steps " + ", ".join(words[:-1]) + " and " + words[-1]


def _names(names: Iterable[str]) -> str:
    return ", ".join(f"“{owner_name(name)}”" for name in names)


def questions_markdown(entries: Mapping[str, Mapping[str, Any]], asked: Mapping[str, tuple[Rubric, JudgeInput]]) -> str:
    """Which question the judge is asked about which steps, and what else it is given."""
    lines = []
    for name, entry in entries.items():
        if name in asked:
            rubric, data = asked[name]
            given = [_NEEDS[need] for need in rubric.needs if need in _NEEDS]
            also = f" Also given {', '.join(given)}." if given else ""
            lines.append(f"- **{owner_name(name)}**: about {_numbers([s.number for s in data.judged])}.{also}")
        else:
            lines.append(f"- **{owner_name(name)}**: {_NOT_ASKED.get(entry['outcome'], 'not asked')}.")
    intro = (
        "Each question is given every step below in order, numbered, as context; it is about the steps named here."
        " Answer the queue's question on what is shown on this page."
    )
    return intro + "\n\n" + "\n".join(lines)


def profile_markdown(asked: Mapping[str, tuple[Rubric, JudgeInput]]) -> str:
    """The reader's profile as the questions that need it are given it, and which questions those are."""
    with_profile = [name for name, (_, data) in asked.items() if data.reader_profile is not None]
    if not with_profile:
        return "No question asked about this case is given the reader's profile."
    profile = asked[with_profile[0]][1].reader_profile or ""
    return f"Given to the judge for {_names(with_profile)} only.\n\n{_quote(profile)}"


def conversation_markdown(asked: Mapping[str, tuple[Rubric, JudgeInput]]) -> str:
    """Every step the judge is given, numbered, with which question is about it, its books and its case note."""
    if not asked:
        return "No question is asked of the judge about this case."
    first = next(iter(asked.values()))[1]
    blocks = [_step_markdown(step.number, asked) for step in first.steps]
    if first.left_out:
        blocks.append(
            "**Steps left out** (they errored, were not applicable in this run, or never ran; nothing in them is"
            " judged): " + "; ".join(first.left_out)
        )
    return "\n\n".join(blocks)


def _step_of(data: JudgeInput, number: int) -> JudgeStep:
    return next(step for step in data.steps if step.number == number)


def _only(names: Sequence[str], every: Sequence[str]) -> str:
    return "" if list(names) == list(every) else f" (given for {_names(names)} only)"


def _step_markdown(number: int, asked: Mapping[str, tuple[Rubric, JudgeInput]]) -> str:
    steps = {name: _step_of(data, number) for name, (_, data) in asked.items()}
    step = next(iter(steps.values()))
    if step.kind == "press":
        return f"### Step {number}: a button press (context only)\n\n{step.reader_text}"
    about = [name for name, s in steps.items() if s.judged]
    lines = [
        f"### Step {number}",
        f"Questions about this step: {_names(about)}" if about else "Context only: no question is about this step.",
        "",
        f"Expected reply: {_EXPECTED_REPLY.get(step.expected_move or '', step.expected_move or '')}",
        "",
        "**Reader:**",
        _quote(step.reader_text),
        "",
        "**Librarian:**",
        _quote(step.reply or ""),
    ]
    every = list(asked)
    with_picks = [name for name, (rubric, _) in asked.items() if "picks" in rubric.needs]
    described = [name for name in with_picks if "description" in asked[name][0].needs]
    # The books as the question that is shown the most of them has them: what each was found for goes only to the
    # question asked book by book, and its lines say so.
    found = [name for name in described if "found_for" in asked[name][0].needs]
    if with_picks:
        picks: tuple[JudgePick, ...] = steps[(found or described or with_picks)[0]].picks
        if picks:
            lines += ["", f"**Books presented, in the order shown**{_only(with_picks, every)}:", ""]
            for position, pick in enumerate(picks, start=1):
                lines += _view_pick(
                    position,
                    pick,
                    described=f"{_only(described, with_picks)}:" if described else None,
                    found_note=_only(found, with_picks),
                )
        else:
            lines += ["", f"**Books presented:** none{_only(with_picks, every)}"]
    with_note = [name for name, s in steps.items() if s.judge_note]
    if with_note:
        note = steps[with_note[0]].judge_note or ""
        lines += ["", f"**Case note for this step**{_only(with_note, every)}:", _quote(note)]
    return "\n".join(lines)


# --- run time ---------------------------------------------------------------------------------


def run_profiles(
    cases: Iterable[Case],
    rubrics: Mapping[str, Rubric],
    real_readers: str,
    load: Callable[[str], str | None],
) -> dict[str, str]:
    """The profiles a run's evidence needs, read once before any case runs.

    Read up front, so no case's thread opens the eval template while a later repeat's run
    database is being copied from it. A profile that cannot be read is left out (its rubric's
    evidence is then ``"unavailable"``); the failure is logged by type only.

    Args:
        cases: The run's cases.
        rubrics: The rubrics.
        real_readers: ``"send"`` or ``"none"``: under ``"none"`` no real reader's profile is read.
        load: Reader key to profile (``judging._ProfileSource.get`` for the run's template).

    Returns:
        Reader key to profile.
    """
    if not any("reader_profile" in rubric.needs for rubric in rubrics.values()):
        return {}
    profiles: dict[str, str] = {}
    for reader in sorted({case.reader for case in cases if not case.holdout}):
        if real_readers == "none" and reader in REAL_READERS:
            continue
        try:
            profile = load(reader)
        except Exception as error:  # noqa: BLE001 - the run goes on; that rubric's evidence is marked unavailable
            logger.warning("could not read a case reader's profile for the review evidence (%s)", type(error).__name__)
            continue
        if profile is not None:
            profiles[reader] = profile
    return profiles


def write_evidence_span(evidence: Mapping[str, Any]) -> None:
    """Write the evidence as a ``review_evidence`` child span of the active ``case`` span."""
    import mlflow

    with mlflow.start_span(name=EVIDENCE_SPAN) as span:
        span.set_inputs({"case_id": evidence["case_id"], "format": evidence["format"]})
        span.set_outputs(dict(evidence))


def evidence_of(trace: Any) -> Mapping[str, Any] | None:
    """The outputs of a trace's ``review_evidence`` span, or None when it has none."""
    for span in trace.data.spans:
        if span.name == EVIDENCE_SPAN and isinstance(span.outputs, Mapping):
            return span.outputs
    return None


def matches_judge(evidence: Mapping[str, Any] | None, rubric_name: str, data: JudgeInput) -> bool:
    """Whether a trace's evidence for a rubric is exactly the input the judge is given now.

    Args:
        evidence: The span's outputs (``evidence_of``), or None.
        rubric_name: The rubric.
        data: The judge's input rebuilt now (``rubrics.prepare_judge_call``).

    Returns:
        True when the span's format holds the input as ``input_to_dict`` writes it, its prompt
        format is this one, and its input equals ``data``.
    """
    if not evidence or evidence.get("format") not in _INPUT_FORMATS:
        return False
    entry = (evidence.get("rubrics") or {}).get(rubric_name)
    if not isinstance(entry, Mapping) or entry.get("prompt_format") != PROMPT_FORMAT_VERSION:
        return False
    if entry.get("outcome") != "judge" or not isinstance(entry.get("input"), Mapping):
        return False
    try:
        return input_from_dict(entry["input"]) == data
    except (KeyError, TypeError, ValueError):
        return False


# --- the custom view --------------------------------------------------------------------------


def _section(key: str, title: str) -> list[dict[str, Any]]:
    span = {"name": EVIDENCE_SPAN}
    return [
        {"id": f"{key}-card", "component": "Card", "child": f"{key}-col", "renderIfSpan": span},
        {"id": f"{key}-col", "component": "Column", "children": [f"{key}-title", f"{key}-text"]},
        {"id": f"{key}-title", "component": "Text", "variant": "h4", "text": title},
        {
            "id": f"{key}-text",
            "component": "Markdown",
            "text": {"$source": "spanField", "spanRef": span, "field": "outputs", "path": [key]},
        },
    ]


_INTRO = (
    "What the judge is given about this conversation, saved when it ran. The judge's answers are not on this"
    " page: answer the question on the right from this page alone. Do not open View full trace while labelling:"
    " it shows the judge's answers. In a queue whose name ends in -tag this page is not the judge's evidence, so"
    " do not answer from it there. If the cards below are empty, this conversation has no saved evidence: skip it."
)


def custom_view() -> dict[str, Any]:
    """The experiment custom view that shows a trace's review evidence, in MLflow 3.18.1's stored format.

    The format is the one MLflow's own demo view (``mlflow.demo.generators.custom_view``)
    stores: ``id``, ``name``, ``label``, ``instruction``, an A2UI ``template`` and
    ``createdAtMs``. It binds only to the ``review_evidence`` span's outputs: no assessment
    source, no metric, no feedback control.
    """
    components = [
        {
            "id": "root",
            "component": "Column",
            "children": ["intro", "questions-card", "profile-card", "conversation-card"],
        },
        {"id": "intro", "component": "Markdown", "text": _INTRO},
        *_section("questions", "Questions asked about this case"),
        *_section("profile", "The reader's profile"),
        *_section("conversation", "The conversation, with the books and their stored tags"),
    ]
    return {
        "id": CUSTOM_VIEW_ID,
        "name": CUSTOM_VIEW_NAME,
        "label": "What the judge is given, without its answers",
        "instruction": (
            "Shows what the judge is given: the questions asked, the reader's profile and the conversation with each"
            " book's stored genres, tropes, style tags and description and the case notes. Never shows the judge's"
            " answers."
        ),
        "template": [{"version": A2UI_VERSION, "updateComponents": {"surfaceId": "main", "components": components}}],
        "createdAtMs": CUSTOM_VIEW_CREATED_AT_MS,
    }


def custom_view_payload() -> str:
    """The view as the experiment tag stores it: compact JSON, as MLflow's demo writes it."""
    return json.dumps(custom_view(), separators=(",", ":"))


def install_custom_view(experiment_id: str) -> str:
    """Save the custom view on an experiment; idempotent.

    Args:
        experiment_id: The experiment the traces are in.

    Returns:
        ``"installed"``, ``"updated"`` (an older definition of this view was replaced) or
        ``"unchanged"``.
    """
    from mlflow import MlflowClient

    client = MlflowClient()
    payload = custom_view_payload()
    current = client.get_experiment(experiment_id).tags.get(CUSTOM_VIEW_TAG)
    if current == payload:
        return "unchanged"
    client.set_experiment_tag(experiment_id, CUSTOM_VIEW_TAG, payload)
    return "installed" if current is None else "updated"


def evidence_path_keys() -> tuple[str, ...]:
    """The keys of the span's outputs that the custom view shows."""
    return ("questions", "profile", "conversation")


__all__ = [
    "CUSTOM_VIEW_ID",
    "CUSTOM_VIEW_NAME",
    "CUSTOM_VIEW_TAG",
    "EVIDENCE_FORMAT",
    "EVIDENCE_SPAN",
    "build_evidence",
    "conversation_markdown",
    "custom_view",
    "custom_view_payload",
    "evidence_of",
    "input_from_dict",
    "input_to_dict",
    "install_custom_view",
    "matches_judge",
    "profile_markdown",
    "questions_markdown",
    "run_profiles",
    "write_evidence_span",
]
