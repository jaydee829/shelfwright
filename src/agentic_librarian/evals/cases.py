"""Eval cases: the TOML file model, its validation, and a stable hash of a case set.

A case names a reader (a persona key) and a list of steps: things the reader says, each with
expectations about the Librarian's reply, or button presses on a pick the Librarian presented.
Expectations are sets and properties, never exact trajectories. The file format is described
in ``evals/cases/README.md``. ``Case.model_dump()`` travels through MLflow as JSON and is
rebuilt with ``Case.model_validate``, so every model here round-trips through JSON.
"""

import hashlib
import json
import re
import tomllib
from collections.abc import Collection, Iterable
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from agentic_librarian.core.formats import CANONICAL_FORMATS
from agentic_librarian.evals.constants import REAL_READERS
from agentic_librarian.evals.errors import EvalInputError

_CASE_ID = re.compile(r"[a-z0-9][a-z0-9_-]*")
HOLDOUT_TAG = "holdout"
# The cases of the comparison of CHAT_SERIES_ORDER (GH #300); a run of nothing else needs a template with
# series data (suite.run_suite).
SERIES_ORDER_TAG = "series_order"
# The cases of the comparison of CHAT_IDEAS (GH #347), and two kinds of request: the first message leaves
# it open what to read ("what next?"), or it asks for books that have just come out.
IDEAS_TAG = "ideas"
# The cases of the first look at a new search, whose answers somebody has read (ADR-127).
IDEAS_LOOK_TAG = "ideas_look"
OPEN_REQUEST_TAG = "open_request"
NEW_RELEASE_TAG = "new_release"
# A request that only the web can answer: a book we may not hold.
EXPLORER_TAG = "explorer"
# Cases that run only when their tag is named (`--cases claude_smoke`): a run without --cases leaves them out
# (`default_cases`), so they never change what a run of every case runs, costs or hashes (GH #190: the Claude route's
# smoke turns, which no Gemini comparison may pick up).
CLAUDE_SMOKE_TAG = "claude_smoke"
APART_TAGS: frozenset[str] = frozenset({CLAUDE_SMOKE_TAG})

# The names a trace reports for the conversational mesh: the four agents and every tool they are
# given (agents/services.py). Kept literal because deriving them would mean importing google.adk
# at import time; test_known_tool_names_match_the_mesh_building_code compares this set with the
# names found in services.py so it cannot drift silently. ADK's ``set_model_response`` (its
# output-schema mechanism) is deliberately absent: it is not something a case may name. The
# Analyst holds one of two taste tools, ``get_reader_profile`` with CHAT_READER_PROFILE on and
# ``get_user_trope_preferences`` otherwise (GH #258); both are known, since a case is run under
# either setting. ``find_books`` is the Librarian's with CHAT_IDEAS on, in the place of the Analyst and
# of ``get_recommendation_candidates`` (GH #347).
KNOWN_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "Librarian",
        "Analyst",
        "Explorer",
        "Critic",
        "add_book_to_history",
        "check_reading_history",
        "enrich_and_persist_work",
        "find_books",
        "get_reader_profile",
        "get_recommendation_candidates",
        "get_to_read_list",
        "get_user_trope_preferences",
        "get_work_details",
        "present_recommendations",
        "recall_pitches",
        "save_to_read",
        "search_internal_database",
        "update_reading_status",
        "update_suggestion_status",
    }
)


class CaseFileError(EvalInputError):
    """A case file is unreadable or breaks the case format; the message names file, case and field."""


class _Strict(BaseModel):
    # A typo in a case file must fail loudly rather than silently weaken an expectation.
    model_config = ConfigDict(extra="forbid")


class PickExpect(_Strict):
    """What the presented picks must satisfy."""

    count: int | None = Field(default=None, ge=0)
    # The kind of book the reader wants: most picks must carry one of these genres and none of
    # must_not_have_genres (GH #334).
    must_have_genres: list[str] = []
    must_not_have_genres: list[str] = []
    must_not_have_tropes: list[str] = []
    must_not_have_styles: list[str] = []
    # Whole words that a book's own text (its description, what the web's pages say) may not tell of unless
    # it denies them: for a refusal that the tags of a new book say nothing about (GH #347).
    must_not_tell_of: list[str] = []
    # Canonical format name: a variant spelling would never equal a stored format, so it is refused.
    must_have_format: str | None = None
    new_authors_only: bool = False
    # Fragments matched like the must_not_have_* ones; each must name some pick's title.
    expect_titles: list[str] = []
    # 1-based number of an earlier recommending step none of whose picks may be presented again.
    not_from_step: int | None = Field(default=None, ge=1)

    @field_validator("must_have_format")
    @classmethod
    def _canonical_format(cls, value: str | None) -> str | None:
        if value is not None and value not in CANONICAL_FORMATS:
            raise EvalInputError(f"unknown format {value!r}; use one of {', '.join(CANONICAL_FORMATS)}")
        return value


class WriteExpect(_Strict):
    """How many rows the turn may add to the reader's lists; ``None`` means not checked."""

    history_added: int | None = Field(default=None, ge=0)
    to_read_added: int | None = Field(default=None, ge=0)
    dismissed_added: int | None = Field(default=None, ge=0)
    # 1-based number of an earlier recommending step: the works added to To Read are exactly its picks.
    saved_picks_of_step: int | None = Field(default=None, ge=1)


class Expect(_Strict):
    """Properties of one Librarian reply."""

    move: Literal["recommend", "clarify", "answer", "act", "decline"]
    tools_any: list[str] = []
    tools_none: list[str] = []
    exclude_expected: list[str] = []
    # Fragments of an earlier step's exclude_expected that the reader asks for after all: refused no longer, from here on.
    takes_back: list[str] = []
    picks: PickExpect | None = None
    writes: WriteExpect | None = None
    # Each [earlier, later]: every call of `later` follows a call of `earlier` that had ended.
    calls_in_order: list[tuple[str, str]] = []
    # What the case-note judge checks; free text, and in a real reader's case it names no title,
    # author or series (see the README).
    judge_note: str | None = None

    @field_validator("tools_any", "tools_none")
    @classmethod
    def _known_names(cls, names: list[str]) -> list[str]:
        unknown = [n for n in names if n not in KNOWN_TOOL_NAMES]
        if unknown:
            raise EvalInputError(f"unknown tool or agent name {', '.join(repr(n) for n in unknown)}")
        return names

    @field_validator("calls_in_order")
    @classmethod
    def _known_pairs(cls, pairs: list[tuple[str, str]]) -> list[tuple[str, str]]:
        unknown = [n for pair in pairs for n in pair if n not in KNOWN_TOOL_NAMES]
        if unknown:
            raise EvalInputError(f"unknown tool or agent name {', '.join(repr(n) for n in unknown)}")
        same = [first for first, second in pairs if first == second]
        if same:
            raise EvalInputError(f"a pair needs two different names; got {', '.join(repr(n) for n in same)} twice")
        return pairs


class Step(_Strict):
    """One turn: the reader says something, or presses a button on a presented pick."""

    say: str | None = Field(default=None, min_length=1)
    expect: Expect | None = None
    press: Literal["save", "not_for_me"] | None = None
    pick: int | None = Field(default=None, ge=1)
    of_step: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def _exactly_one_kind(self) -> "Step":
        if self.say is not None and self.press is not None:
            raise EvalInputError("a step is either say or press, not both")
        if self.say is None and self.press is None:
            raise EvalInputError("a step needs either say or press")
        if self.say is not None:
            if self.expect is None:
                raise EvalInputError("a say step needs expect")
            if self.pick is not None or self.of_step is not None:
                raise EvalInputError("pick and of_step belong to press steps, not say steps")
        else:
            if self.pick is None:
                raise EvalInputError("a press step needs pick")
            if self.expect is not None:
                raise EvalInputError("a press step takes no expect")
        return self


class Case(_Strict):
    """A scripted conversation with one reader."""

    id: str
    reader: str
    tags: list[str] = []
    steps: list[Step] = Field(min_length=1)
    # Run against the reader's hold-out variant and scored by the hold-out grader. Whether the
    # variant exists is the suite's check, made before any case runs.
    holdout: bool = False

    @field_validator("id")
    @classmethod
    def _plain_id(cls, value: str) -> str:
        if not _CASE_ID.fullmatch(value):
            raise EvalInputError(f"id must match [a-z0-9][a-z0-9_-]*; got {value!r}")
        return value

    @model_validator(mode="after")
    def _presses_target_recommendations(self) -> "Case":
        for index, step in enumerate(self.steps):
            if step.press is None:
                continue
            number = index + 1
            if step.of_step is not None:
                if step.of_step > index:
                    raise EvalInputError(f"step {number}: of_step must point at an earlier step; got {step.of_step}")
                target = self.steps[step.of_step - 1]
                if target.expect is None or target.expect.move != "recommend":
                    raise EvalInputError(
                        f"step {number}: of_step {step.of_step} is not a step that expects move 'recommend'"
                    )
            elif self.press_target(index) is None:
                raise EvalInputError(f"step {number}: press has no earlier step that expects move 'recommend'")
        return self

    @model_validator(mode="after")
    def _earlier_step_references(self) -> "Case":
        for index, step in enumerate(self.steps):
            expect = step.expect
            if expect is None:
                continue
            references = (
                ("not_from_step", expect.picks.not_from_step if expect.picks else None),
                ("saved_picks_of_step", expect.writes.saved_picks_of_step if expect.writes else None),
            )
            for field, target_number in references:
                if target_number is None:
                    continue
                if target_number > index:
                    raise EvalInputError(
                        f"step {index + 1}: {field} must point at an earlier step; got {target_number}"
                    )
                target = self.steps[target_number - 1].expect
                if target is None or target.move != "recommend":
                    raise EvalInputError(
                        f"step {index + 1}: {field} {target_number} is not a step that expects move 'recommend'"
                    )
        return self

    @model_validator(mode="after")
    def _only_a_refusal_is_taken_back(self) -> "Case":
        refused: set[str] = set()
        for number, step in enumerate(self.steps, start=1):
            if step.expect is None:
                continue
            never = [fragment for fragment in step.expect.takes_back if fragment not in refused]
            if never:
                raise EvalInputError(
                    f"step {number}: takes_back {', '.join(map(repr, never))} is in no earlier step's exclude_expected"
                )
            refused = (refused - set(step.expect.takes_back)) | set(step.expect.exclude_expected)
        return self

    @model_validator(mode="after")
    def _holdout_needs_a_recommendation(self) -> "Case":
        if self.holdout and not any(s.expect is not None and s.expect.move == "recommend" for s in self.steps):
            raise EvalInputError("field 'holdout': a hold-out case needs a step that expects move 'recommend'")
        return self

    def press_target(self, index: int) -> int | None:
        """The recommending step a press step acts on.

        Args:
            index: Zero-based index of the press step in ``steps``.

        Returns:
            The 1-based number of the step: ``of_step`` when given, else the latest earlier step
            that expects ``move = "recommend"``; ``None`` when there is none.
        """
        if self.steps[index].of_step is not None:
            return self.steps[index].of_step
        for earlier in range(index - 1, -1, -1):
            expect = self.steps[earlier].expect
            if expect is not None and expect.move == "recommend":
                return earlier + 1
        return None


def _describe(location: tuple[int | str, ...]) -> str:
    # Steps are numbered from 1 in messages, as `of_step` and `pick` are in the files.
    if len(location) >= 2 and location[0] == "steps" and isinstance(location[1], int):
        rest = ".".join(str(part) for part in location[2:])
        return f"step {location[1] + 1}" + (f": field '{rest}'" if rest else "")
    return f"field '{'.'.join(str(part) for part in location)}'" if location else ""


def _explain(error: ValidationError, path: Path, case_id: str) -> CaseFileError:
    lines = []
    for item in error.errors():
        where = _describe(item["loc"])
        message = item["msg"].removeprefix("Value error, ")
        lines.append(f"{path.name}: case {case_id!r}: {where + ': ' if where else ''}{message}")
    return CaseFileError("\n".join(lines))


def read_case_file(path: Path) -> list[dict]:
    """The raw ``[[case]]`` tables of one case file, before validation.

    Args:
        path: A ``*.toml`` case file.

    Returns:
        The case tables, as TOML parsed them.

    Raises:
        CaseFileError: If the file is not valid TOML, has a top-level key other than ``case``,
            holds something other than ``[[case]]`` tables there, or holds no case.
    """
    try:
        with Path(path).open("rb") as handle:
            document = tomllib.load(handle)
    except tomllib.TOMLDecodeError as error:
        raise CaseFileError(f"{path.name}: not valid TOML: {error}") from error
    unknown = sorted(set(document) - {"case"})
    if unknown:
        raise CaseFileError(f"{path.name}: unknown top-level key {', '.join(map(repr, unknown))}; use [[case]] tables")
    raw_cases = document.get("case", [])
    if not isinstance(raw_cases, list) or not all(isinstance(raw, dict) for raw in raw_cases):
        raise CaseFileError(f"{path.name}: 'case' must be [[case]] tables")
    if not raw_cases:
        raise CaseFileError(f"{path.name}: holds no case; remove the file or add [[case]] tables")
    return raw_cases


def load_cases(directory: Path, personas: Collection[str]) -> list[Case]:
    """Load and validate every ``*.toml`` case file in a directory.

    Args:
        directory: The cases directory, e.g. ``evals/cases``.
        personas: The valid reader keys: persona keys, plus ``reader_a`` and ``reader_b`` when the
            caller has those readers.

    Returns:
        All cases, ordered by id.

    Raises:
        CaseFileError: If a file is not valid TOML, holds no case or something other than
            ``[[case]]`` tables, breaks the case format, names an unknown reader, reuses a
            case id (within or across files), or carries the ``holdout`` tag without
            ``holdout = true`` or the reverse.
    """
    readers = set(personas)
    cases: list[Case] = []
    origin: dict[str, str] = {}
    for path in sorted(Path(directory).glob("*.toml")):
        for raw in read_case_file(path):
            case_id = str(raw.get("id", "<no id>"))
            try:
                case = Case.model_validate(raw)
            except ValidationError as error:
                raise _explain(error, path, case_id) from error
            if case.reader not in readers:
                raise CaseFileError(
                    f"{path.name}: case {case.id!r}: field 'reader': unknown reader {case.reader!r}; known: {', '.join(sorted(readers))}"
                )
            titled = [
                number
                for number, step in enumerate(case.steps, start=1)
                if step.expect is not None and step.expect.picks is not None and step.expect.picks.expect_titles
            ]
            if case.reader in REAL_READERS and titled:
                # A title fragment in a real reader's case would hint at what they read.
                raise CaseFileError(
                    f"{path.name}: case {case.id!r}: step {titled[0]}: field 'expect.picks.expect_titles': "
                    f"not allowed for the real reader {case.reader!r}; their cases name no title"
                )
            tagged = HOLDOUT_TAG in case.tags
            if tagged != case.holdout:
                # Only the loader checks this, not Case: a case read back from an old trace
                # must still validate. Either half alone runs the case ungraded or unfound.
                problem = (
                    f"tagged {HOLDOUT_TAG!r} but 'holdout' is not true; a hold-out case sets holdout = true"
                    if tagged
                    else f"'holdout' is true but the case lacks the {HOLDOUT_TAG!r} tag; add it to tags"
                )
                raise CaseFileError(f"{path.name}: case {case.id!r}: field 'holdout': {problem}")
            apart = sorted(APART_TAGS & set(case.tags))
            if apart and len(set(case.tags)) > 1:
                # Another tag would put the case in that tag's runs, which the apart tag exists to keep it out of.
                raise CaseFileError(
                    f"{path.name}: case {case.id!r}: field 'tags': a case tagged {apart[0]!r} carries that tag alone,"
                    " so that no other selection runs it"
                )
            if case.id in origin:
                raise CaseFileError(f"{path.name}: case {case.id!r}: duplicate case id (also in {origin[case.id]})")
            origin[case.id] = path.name
            cases.append(case)
    return sorted(cases, key=lambda c: c.id)


def case_set_hash(cases: list[Case]) -> str:
    """A stable fingerprint of a case set.

    Args:
        cases: The cases to fingerprint.

    Returns:
        A SHA-256 hex digest of the canonical JSON of the cases sorted by id: it changes when any
        field of any case changes, and not when cases or files are reordered.
    """
    canonical = json.dumps(
        [case.model_dump(mode="json") for case in sorted(cases, key=lambda c: c.id)],
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def default_cases(cases: Iterable[Case]) -> list[Case]:
    """The cases a run without ``--cases`` runs: all but those carrying a tag of ``APART_TAGS``, in their order."""
    return [case for case in cases if not APART_TAGS & set(case.tags)]
